"""Chat workflow tests. Native Git, disposable HOME and file-only origins."""
import os
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import git_github, git_repository, git_sync
from devtonic_suite.project import Project, ProjectError


class Checkout(unittest.TestCase):
    branch = 'feat/workflow'

    def setUp(self):
        if not shutil.which('git'):
            self.skipTest('Local Git required')
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'WINDIR') if k in os.environ}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), HERMES_HOME=str(self.home / 'profile'),
                   TMPDIR=str(self.home), TMP=str(self.home), TEMP=str(self.home),
                   GIT_ALLOW_PROTOCOL='file', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT='0')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.object(git_github, '_executable', return_value=None))
        self.root = self.home / 'working copy'
        self.origin = self.home / 'origin.git'
        self.peer = self.home / 'peer'
        for folder, flags in [(self.origin, ['--bare']), (self.root, [])]:
            self.git('init', '--template=', '--initial-branch=main', *flags, str(folder), cwd=self.home)
        self.git('remote', 'add', 'origin', str(self.origin))
        self.base = self.commit('first')
        self.git('push', '-u', 'origin', 'main')
        self.git('clone', '--template=', '--no-local', str(self.origin), str(self.peer), cwd=self.home)
        self.confirm = Mock(return_value=True)
        self.stopped = Event()
        self.share = Mock(return_value=None)
        self.project = Project(self.root).for_tools(git_setup=True)

    def git(self, *args, cwd=None):
        return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=demo@example.invalid',
                                        *args], cwd=cwd or self.root, timeout=15, stderr=subprocess.PIPE).decode().strip()

    def commit(self, text, path='note.txt', cwd=None):
        (cwd or self.root).joinpath(path).write_bytes((text + '\n').encode())
        self.git('add', '--', path, cwd=cwd)
        self.git('commit', '-qm', 'Fixture edit', cwd=cwd)
        return self.git('rev-parse', 'HEAD', cwd=cwd)

    def tool(self, name, *, review=None, **args):
        from devtonic_suite import git_workflow
        options = {} if review is None else {'review': review}
        result = git_workflow.perform(self.project, name, args, self.confirm, self.stopped, self.share, **options)
        self.assertNotIn('ok', result)
        self.assertNotIn(str(self.home), repr(result))
        return result

    def feature(self):
        self.git('switch', '-c', self.branch)
        return self.commit('second')


class BranchTests(Checkout):
    def test_create_branch_keeps_dirty_main_then_commit_and_push_the_recovered_work(self):
        from devtonic_suite import git_setup

        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        sibling = self.home / 'other checkout'
        self.git('worktree', 'add', '-b', 'separate', str(sibling), 'HEAD')
        (sibling / 'note.txt').write_bytes(b'other work\n')
        note = self.root / 'note.txt'
        note.write_bytes(b'staged\n')
        self.git('add', note.name)
        note.write_bytes(b'still editing\n')
        files = [self.root / f'change-{i}.txt' for i in range(62)]
        for path in files:
            path.write_bytes(path.name.encode() + b'\n')
        index = self.root / '.git/index'
        before = [p.read_bytes() for p in [index, note, *files]]
        branch = 'recovery/stages-01-07'
        result = self.tool('git_create_branch', branch=branch, head=self.base)
        self.assertEqual((result['branch'], result['head']), (branch, self.base))
        self.assertIn('staged, unstaged and untracked', self.confirm.call_args.args[1])
        self.assertIn('origin', self.confirm.call_args.args[1])
        self.assertEqual([p.read_bytes() for p in [index, note, *files]], before)
        self.assertFalse(self.git('branch', '--list', branch, cwd=self.origin))
        self.assertEqual(self.git('show', ':note.txt'), 'staged')
        self.assertEqual(self.git('rev-parse', 'main'), self.base)
        with self.assertRaisesRegex(ProjectError, 'clean'):
            self.tool('git_push', branch=branch, head=self.base)
        self.confirm.assert_called_once()
        paths = [p.name for p in [note, *files]]
        git_setup.perform(self.project, 'git_stage', dict(paths=paths), self.confirm, self.stopped, self.share)
        head = git_setup.perform(self.project, 'git_commit', dict(message='Recover the reviewed changes'),
                                 self.confirm, self.stopped, self.share)['head']
        self.assertEqual(self.git('rev-parse', 'HEAD^'), self.base)
        self.assertEqual(self.tool('git_push', branch=branch, head=head)['head'], head)
        self.assertEqual(self.git('rev-parse', branch, cwd=self.origin), head)
        self.assertEqual(self.git('show', branch + ':note.txt', cwd=self.origin), 'still editing')
        self.assertCountEqual(self.git('ls-tree', '-r', '--name-only', branch, cwd=self.origin).splitlines(), paths)
        self.assertEqual(self.git('rev-parse', 'main', cwd=self.origin), self.base)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('rev-parse', 'HEAD', cwd=sibling), self.base)
        self.assertEqual((sibling / 'note.txt').read_bytes(), b'other work\n')

    def test_local_recovery_is_explicit_and_never_contacts_origin_or_overwrites_a_ref(self):
        self.git('switch', '-c', 'work')
        (self.root / 'note.txt').write_bytes(b'keep\n')
        with patch.object(git_sync, '_Remote') as remote:
            for extra in [dict(localOnly='true'), dict(localOnly=1), dict(localOnly=True, force=True)]:
                with self.assertRaises(ProjectError):
                    self.tool('git_create_branch', branch=self.branch, head=self.base, **extra)
            for branch in ['main', 'master', 'work', 'work/other', '--force']:
                with self.assertRaises(ProjectError):
                    self.tool('git_create_branch', branch=branch, head=self.base, localOnly=True)
            with self.assertRaises(ProjectError):
                self.tool('git_create_branch', branch=self.branch, head='e' * 40, localOnly=True)
            self.confirm.assert_not_called()
            result = self.tool('git_create_branch', branch=self.branch, head=self.base, localOnly=True)
            remote.assert_not_called()
        self.assertEqual(result['branch'], self.branch)
        self.assertIn('not checked', result['message'])
        self.assertIn('local only', self.confirm.call_args.args[1].lower())
        self.assertEqual(self.git('rev-parse', 'work'), self.base)
        self.assertEqual((self.root / 'note.txt').read_bytes(), b'keep\n')

    def test_local_recovery_can_anchor_a_dirty_detached_head(self):
        self.git('switch', '--detach', 'HEAD')
        head = self.commit('detached work')
        (self.root / 'note.txt').write_bytes(b'in progress\n')
        self.git('remote', 'remove', 'origin')
        result = self.tool('git_create_branch', branch=self.branch, head=head, localOnly=True)
        self.assertEqual((result['branch'], result['head']), (self.branch, head))
        self.assertEqual(self.git('rev-parse', 'main'), self.base)
        self.assertEqual(self.git('show', 'HEAD:note.txt'), 'detached work')
        self.assertEqual((self.root / 'note.txt').read_bytes(), b'in progress\n')

    def test_missing_origin_explains_local_recovery_without_an_implicit_fallback(self):
        self.git('remote', 'remove', 'origin')
        (self.root / 'note.txt').write_bytes(b'in progress\n')
        with self.assertRaisesRegex(ProjectError, 'localOnly'):
            self.tool('git_create_branch', branch=self.branch, head=self.base)
        self.confirm.assert_not_called()
        self.assertEqual(self.git('branch', '--show-current'), 'main')

    def test_managed_branch_cannot_request_local_only_recovery(self):
        from devtonic_suite import git_workflow

        args = dict(branch=self.branch, head=self.base)
        with patch.object(git_sync, '_Remote') as remote, self.assertRaises(ProjectError):
            git_workflow.perform(self.project, 'git_create_branch', dict(args, localOnly=True),
                                 self.confirm, self.stopped, self.share, stage_start=True)
        remote.assert_not_called()
        self.confirm.assert_not_called()
        self.assertFalse(self.git('branch', '--list', self.branch))
        result = git_workflow.perform(self.project, 'git_create_branch', args, self.confirm,
                                      self.stopped, self.share, stage_start=True)
        self.assertEqual(result['branch'], self.branch)
        self.confirm.assert_called_once()
        self.assertIn('origin', self.confirm.call_args.args[1])

    def test_recovery_only_needs_git_metadata_not_a_complete_file_scan(self):
        from devtonic_suite import studio_git

        (self.root / 'note.txt').write_bytes(b'partly staged\n')
        self.git('add', 'note.txt')
        (self.root / 'note.txt').write_bytes(b'in progress\n')
        with patch.object(studio_git._Reader, 'changes', side_effect=AssertionError('Unexpected scan')):
            result = self.tool('git_create_branch', branch=self.branch, head=self.base, localOnly=True)
        self.assertEqual(result['branch'], self.branch)
        self.assertEqual(self.git('show', ':note.txt'), 'partly staged')
        self.assertEqual((self.root / 'note.txt').read_bytes(), b'in progress\n')

    def test_real_feature_publication_and_next_stage_start(self):
        # Match a Git for Windows transport default. The isolated checkout
        # checks intentionally don't read machine or user conversion settings.
        settings = self.home / '.gitconfig'
        settings.write_bytes(b'[core]\n\tautocrlf = true\n')
        def action(name, branch, head, expected):
            result = self.tool(name, branch=branch, head=head)
            self.assertEqual(set(result), {'branch', 'head', 'message'})
            self.assertTrue(result['message'])
            self.assertEqual((result['branch'], result['head']), (branch, expected))
            self.assertEqual(self.git('branch', '--show-current'), branch)
            self.assertEqual(self.git('rev-parse', 'HEAD'), expected)
            self.assertEqual(self.git('status', '--porcelain'), '')
            self.confirm.assert_called_once()
            prompt = '\n'.join(self.confirm.call_args.args)
            for value in (branch, head, str(self.root)):
                self.assertIn(value, prompt)
            self.confirm.reset_mock()

        action('git_create_branch', self.branch, self.base, self.base)
        head = self.commit('second')
        action('git_push', self.branch, head, head)
        self.assertEqual(self.git('rev-parse', self.branch, cwd=self.origin), head)
        self.assertEqual(self.git('rev-parse', 'main', cwd=self.origin), self.base)
        self.assertEqual(self.git('rev-parse', '@{upstream}'), head)
        newer = self.commit('corrected')
        action('git_push', self.branch, newer, newer)
        self.assertEqual(self.git('rev-parse', self.branch, cwd=self.origin), newer)
        action('git_switch_branch', 'main', newer, self.base)
        landed = self.commit('landed', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        action('git_pull', 'main', self.base, landed)
        action('git_create_branch', 'feat/next', landed, landed)
        self.assertEqual((self.root / 'note.txt').read_bytes(), b'landed\n')
        self.assertEqual(settings.read_bytes(), b'[core]\n\tautocrlf = true\n')
        self.assertNotIn('autocrlf', self.git('config', '--local', '--list'))

    def test_worker_pull_preserves_explicit_repository_autocrlf(self):
        (self.home / '.gitconfig').write_bytes(b'[core]\n\tautocrlf = false\n')
        self.git('config', '--local', 'core.autocrlf', 'true')
        landed = self.commit('landed', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        result = self.tool('git_pull', branch='main', head=self.base)
        self.assertEqual(result['head'], landed)
        self.assertEqual((self.root / 'note.txt').read_bytes(), b'landed\r\n')
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_assisted_pull_never_adds_a_file_inside_an_ignored_worktree(self):
        sibling = self.root / 'neighbor'
        exclude = self.root / '.git/info/exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_bytes(b'/neighbor/\n')
        self.git('worktree', 'add', '-b', 'separate', str(sibling), 'HEAD')
        (self.peer / 'neighbor').mkdir()
        upstream = self.commit('new', 'neighbor/added.txt', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        self.assertEqual(self.git('status', '--porcelain'), '')
        with self.assertRaises(ProjectError):
            self.tool('git_pull', branch='main', head=self.base)
        self.confirm.assert_called_once()
        self.assertEqual(self.git('rev-parse', 'origin/main'), upstream)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertFalse((sibling / 'added.txt').exists())
        self.assertEqual(self.git('status', '--porcelain', cwd=sibling), '')

    def test_assisted_pull_still_requires_reviewable_changes(self):
        (self.peer / '.github').mkdir()
        self.commit('not part of the editor listing', '.github/CONTRIBUTING.md', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        with self.assertRaises(ProjectError):
            self.tool('git_pull', branch='main', head=self.base)
        self.confirm.assert_called_once()
        self.assertNotIn('CONTRIBUTING.md', str(self.share.call_args_list))
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertFalse((self.root / '.github').exists())

    def test_switch_restores_root_gitignore_only_under_setup_grant(self):
        self.feature()
        head = self.commit('build/', '.gitignore')
        self.assertTrue((self.root / '.gitignore').exists())
        self.project = Project(self.root).for_tools()
        with self.assertRaises(ProjectError):
            self.tool('git_switch_branch', branch='main', head=head)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.project = self.project.for_tools(git_setup=True)
        self.tool('git_switch_branch', branch='main', head=head)
        self.assertFalse((self.root / '.gitignore').exists())
        self.tool('git_switch_branch', branch=self.branch, head=self.base)
        self.assertEqual((self.root / '.gitignore').read_bytes(), b'build/\n')

    def test_existing_remote_name_and_actual_default_are_blocked_even_without_tracking(self):
        self.git('push', 'origin', 'main:refs/heads/' + self.branch, cwd=self.peer)
        with self.assertRaises(ProjectError):
            self.tool('git_create_branch', branch=self.branch, head=self.base)
        self.git('symbolic-ref', 'HEAD', 'refs/heads/' + self.branch, cwd=self.origin)
        head = self.feature()
        with self.assertRaises(ProjectError):
            self.tool('git_push', branch=self.branch, head=head)
        self.assertEqual(self.git('rev-parse', self.branch, cwd=self.origin), self.base)

    def test_no_contact_if_refused_stopped_or_scope_changed_at_review(self):
        with patch.object(git_sync._Remote, 'call') as remote:
            for value in (False, None, 1):
                self.confirm.return_value = value
                for name, branch in [('git_pull', 'main'), ('git_create_branch', self.branch)]:
                    with self.assertRaises(ProjectError):
                        self.tool(name, branch=branch, head=self.base)
            self.confirm.side_effect = lambda *_: self.stopped.set() or True
            with self.assertRaises(ProjectError):
                self.tool('git_create_branch', branch=self.branch, head=self.base)
            self.stopped.clear()
            head = self.feature()
            self.confirm.side_effect = lambda *_: self.git('remote', 'set-url', 'origin', str(self.peer)) or True
            with self.assertRaises(ProjectError):
                self.tool('git_push', branch=self.branch, head=head)
            remote.assert_not_called()
        self.assertEqual(self.git('branch', '--show-current'), self.branch)
        self.assertFalse(self.git('branch', '--list', self.branch, cwd=self.origin))

    def test_direct_base_push_unsafe_arguments_and_dirty_or_stale_checkout(self):
        for branch in ('main', 'master', 'release'):
            if branch != 'main':
                self.git('switch', '-c', branch)
            if branch == 'release':
                self.git('update-ref', 'refs/remotes/origin/release', self.base)
                self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/release')
            with self.subTest(branch=branch), self.assertRaises(ProjectError):
                self.tool('git_push', branch=branch, head=self.base)
        self.git('switch', 'main')
        for args in [dict(branch='--help'), dict(branch='refs/heads/other'), dict(branch='main'),
                     dict(branch='master'), dict(branch='MAIN'), dict(branch='release'), dict(head='0' * 40), dict(force=True),
                     dict(head='b' * 40), dict(head=self.base[:10])]:
            with self.subTest(args=args), self.assertRaises(ProjectError):
                self.tool('git_create_branch', **{**dict(branch=self.branch, head=self.base), **args})
        (self.root / '.env').write_text('hidden')
        for name, branch in [('git_switch_branch', 'release'), ('git_pull', 'main')]:
            with self.assertRaises(ProjectError):
                self.tool(name, branch=branch, head=self.base)
        self.confirm.assert_not_called()
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        result = self.tool('git_create_branch', branch=self.branch, head=self.base)
        self.assertEqual(result['branch'], self.branch)
        self.assertNotIn('.env', repr((result, self.share.call_args_list, self.confirm.call_args_list)))
        self.assertEqual((self.root / '.env').read_text(), 'hidden')

    def test_branch_requires_live_synced_main_and_pull_never_merges_or_accepts_ahead(self):
        self.git('branch', 'local')
        ahead = self.commit('unpublished')
        with self.assertRaises(ProjectError):
            self.tool('git_pull', branch='main', head=ahead)
        other = self.commit('remote', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        for name, branch in [('git_create_branch', self.branch), ('git_pull', 'main')]:
            with self.assertRaises(ProjectError):
                self.tool(name, branch=branch, head=ahead)
        self.assertEqual(self.git('rev-parse', 'HEAD'), ahead)
        self.assertEqual(self.git('rev-parse', 'main', cwd=self.origin), other)
        self.assertFalse(self.git('branch', '--list', self.branch))
        self.assertFalse((self.root / '.git/MERGE_HEAD').exists())

    def test_stale_tracking_does_not_authorize_branch_or_overwrite_remote_feature(self):
        self.commit('remote', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        with self.assertRaises(ProjectError):
            self.tool('git_create_branch', branch=self.branch, head=self.base)
        head = self.feature()
        self.git('switch', '-c', self.branch, cwd=self.peer)
        peer_head = self.commit('peer', cwd=self.peer)
        self.git('push', 'origin', self.branch, cwd=self.peer)
        with self.assertRaises(ProjectError):
            self.tool('git_push', branch=self.branch, head=head)
        self.assertEqual(self.git('rev-parse', self.branch, cwd=self.origin), peer_head)

    def test_refuses_private_intermediate_commit_and_protected_checkout(self):
        self.feature()
        self.commit('withheld', '.env')
        self.git('rm', '.env')
        self.git('commit', '-qm', 'Remove private file')
        with self.assertRaises(ProjectError):
            self.tool('git_push', branch=self.branch, head=self.git('rev-parse', 'HEAD'))
        self.assertFalse(self.git('branch', '--list', self.branch, cwd=self.origin))
        self.commit('protected', 'fixture.gate')
        with self.assertRaises(ProjectError):
            self.tool('git_switch_branch', branch='main', head=self.git('rev-parse', 'HEAD'))
        self.assertEqual(self.git('branch', '--show-current'), self.branch)
        self.git('switch', 'main')
        self.commit('protected', 'fixture.gate', cwd=self.peer)
        self.git('push', 'origin', 'main', cwd=self.peer)
        with self.assertRaises(ProjectError):
            self.tool('git_pull', branch='main', head=self.base)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertFalse((self.root / 'fixture.gate').exists())

    def test_switch_refuses_late_change_and_push_refuses_alternate_destination(self):
        head = self.feature()
        note = self.root / 'note.txt'
        self.confirm.side_effect = lambda *_: note.write_text('late edit') > 0
        with self.assertRaises(ProjectError):
            self.tool('git_switch_branch', branch='main', head=head)
        self.assertEqual(note.read_text(), 'late edit')
        note.write_bytes(b'second\n')
        self.confirm.side_effect = None
        self.git('remote', 'set-url', '--push', 'origin', str(self.peer))
        with self.assertRaises(ProjectError):
            self.tool('git_push', branch=self.branch, head=head)
        for dest in (self.peer, self.origin):
            self.assertFalse(self.git('branch', '--list', self.branch, cwd=dest))


def connection(*nodes):
    return dict(nodes=list(nodes), pageInfo={'hasNextPage': False}, totalCount=len(nodes))


class PullTests(Checkout):
    """Mock only gh's JSON transport. Keep its account, identity and PR validation."""
    target = 'fixture-org/sample'
    login = 'fixture'
    merged = 'b' * 40

    def setUp(self):
        super().setUp()
        self.head = self.feature()
        self.git('push', '-u', 'origin', self.branch)
        self.git('remote', 'set-url', 'origin', f'https://github.com/{self.target}.git')
        # Never allow a network-capable Git command or a real gh invocation.
        original = git_sync._Remote.call

        def local(remote, *args, **options):
            self.assertEqual(args[:2], ('remote', 'get-url'))
            return original(remote, *args, **options)

        self.enterContext(patch.object(git_sync._Remote, 'call', local))
        self.enterContext(patch.object(git_github, '_executable', return_value=Path(shutil.which('git'))))
        self.cli = self.enterContext(patch.object(git_github._GitHub, 'run', side_effect=self.run_gh))
        self.viewer = self.login
        self.account = self.login
        self.repo_id = 'R_1'
        self.queries, self.mutations = [], []
        self.after_query = self.after_mutation = None
        self.create = dict(login=self.login, base='main', head=self.head, title='A change',
                           body='## Changes\nUpdate the note.\n\n## Tests\nPassed the local tests.')
        self.read = dict(login=self.login, number=12, head=self.head, base='main')
        self.merge = dict(**self.read, baseHead=self.base)
        self.url = f'https://github.com/{self.target}/pull/12'
        self.refs = dict(head=dict(name=self.branch, target={'oid': self.head}),
                         base=dict(name='main', target={'oid': self.base}))
        self.checks = connection({'__typename': 'CheckRun', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
                                 {'__typename': 'StatusContext', 'state': 'SUCCESS'})
        self.commit_status = dict(oid=self.head, statusCheckRollup=dict(state='SUCCESS', contexts=self.checks))
        self.rule = dict(requiresApprovingReviews=True, requiredApprovingReviewCount=1)
        self.opinion = dict(state='APPROVED', commit={'oid': self.head})
        self.row = dict(id='PR_1', number=12, url=self.url, state='OPEN', title=self.create['title'],
                        author={'login': self.login}, body=self.create['body'], isDraft=False, isCrossRepository=False,
                        baseRepository={'id': 'R_1'}, headRepository={'id': 'R_1'}, headRefName=self.branch,
                        headRefOid=self.head, baseRefName='main', baseRefOid=self.base, headRef=self.refs['head'],
                        baseRef=dict(self.refs['base'], branchProtectionRule=self.rule), mergeable='MERGEABLE',
                        mergeStateStatus='CLEAN', autoMergeRequest=None, reviewDecision='APPROVED',
                        reviewThreads=connection(), latestOpinionatedReviews=connection(self.opinion),
                        commits={'nodes': [{'commit': self.commit_status}]})

    def run_gh(self, *args, packet=None):
        self.assertTrue(self.confirm.called, 'No gh before confirmation')
        if args[:2] == ('auth', 'status'):
            self.assertIn('--no-refresh', args)
            return [dict(login=self.account, active=True, state='success')]
        self.assertEqual(args, ('api', 'graphql', '--method', 'POST', '--input', '-'))
        query, variables = packet['query'], packet['variables']
        if 'mutation' in query:
            self.mutations.append(packet)
            action = 'createPullRequest' if 'createPullRequest' in query else 'mergePullRequest'
            if action == 'mergePullRequest':
                self.row.update(state='MERGED', merged=True,
                                mergeCommit=dict(oid=self.merged, parents=connection({'oid': self.base}),
                                                 tree={'oid': self.git('rev-parse', 'HEAD^{tree}')}),
                                baseRef=dict(name='main', target={'oid': self.merged}))
            result = {action: {'pullRequest': deepcopy(self.row)}}
            if self.after_mutation:
                self.after_mutation()
        else:
            self.queries.append(packet)
            self.assertEqual((variables['owner'], variables['name']), tuple(self.target.split('/')))
            if 'number' in variables:
                self.assertEqual(variables['number'], 12)
            result = dict(viewer={'login': self.viewer}, repository=dict(id=self.repo_id, nameWithOwner=self.target,
                          pullRequest=deepcopy(self.row), **deepcopy(self.refs)))
            if self.after_query:
                self.after_query()
        return {'data': result}

    def test_create_publishes_only_reviewed_text_and_reads_back(self):
        result = self.tool('github_create_pr', **self.create)
        self.assertEqual((result['url'], result['number'], result['head'], result['base']),
                         (self.url, 12, self.head, 'main'))
        self.assertEqual(set(result), {'url', 'number', 'head', 'base', 'message'})
        self.assertEqual(len(self.queries), 2)
        self.assertEqual(len(self.mutations), 1)
        self.assertEqual(self.mutations[0]['variables']['input'], dict(repositoryId='R_1', headRefName=self.branch,
                         baseRefName='main', title=self.create['title'], body=self.create['body'], draft=False))
        self.confirm.assert_called_once()
        for value in (*self.create.values(), self.target, self.branch):
            self.assertIn(value, '\n'.join(self.confirm.call_args.args))

    def test_create_revalidates_origin_head_account_and_mismatched_readback(self):
        self.refs['head']['target']['oid'] = self.base
        with self.assertRaises(ProjectError):
            self.tool('github_create_pr', **self.create)
        self.refs['head']['target']['oid'] = self.head
        self.after_query = lambda: setattr(self, 'account', 'another')
        with self.assertRaises(ProjectError):
            self.tool('github_create_pr', **self.create)
        self.assertFalse(self.mutations)
        self.after_query, self.account = None, self.login
        self.after_mutation = lambda: self.row.update(body='different')
        with self.assertRaises(ProjectError):
            self.tool('github_create_pr', **self.create)
        self.assertEqual(len(self.mutations), 1)

    def test_review_shares_verified_actual_patch_only_and_status_never_shares_text(self):
        reviewed = self.tool('github_review_pr', **self.read)
        self.confirm.assert_called_once()
        self.assertIn(reviewed['diff'], self.confirm.call_args.args[1])
        self.assertIn('-first\n+second\n', reviewed['diff'])
        self.assertIn('note.txt', reviewed['diff'])
        self.assertTrue(any('second' in str(c) for c in self.share.call_args_list))
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.head)
        status = self.tool('github_pr_status', **self.read)
        self.assertNotIn('diff', status)
        self.assertNotIn('feedback', status)
        for result in (reviewed, status):
            self.assertEqual((result['url'], result['number'], result['branch'], result['head'], result['base'],
                              result['baseHead'], result['state']),
                             (self.url, 12, self.branch, self.head, 'main', self.base, 'OPEN'))
            self.assertIs(result['ready'], True)
            self.assertIsInstance(result['reason'], str)
            self.assertEqual(result['checks']['passed'], 2)
            self.assertEqual(result['reviews']['approvals'], 1)
            self.assertNotIn(self.create['body'], str(result))
        self.assertFalse(self.mutations)
        for field in ('baseRefOid', 'headRepository', 'baseRef', 'headRef', 'reviewThreads', 'reviewDecision',
                      'statusCheckRollup', 'contexts', 'CheckRun', 'StatusContext', 'latestOpinionatedReviews'):
            self.assertIn(field, self.queries[0]['query'])

    def reviewed(self):
        binding = {}
        result = self.tool('github_review_pr', review=binding, **self.read)
        self.assertTrue(result['ready'])
        self.assertTrue(binding)
        for private in (self.repo_id, self.row['id'], str(self.root)):
            self.assertNotIn(private, str(result))
            self.assertNotIn(private, str(self.share.call_args_list))
        return binding

    def test_host_review_is_one_use_and_not_transferable_to_another_dict(self):
        binding = self.reviewed()
        for other in ({}, binding.copy(), deepcopy(binding)):
            with self.assertRaises(ProjectError):
                self.tool('github_merge_pr', review=other, **self.merge)
        self.assertFalse(self.mutations)
        self.assertEqual(self.tool('github_merge_pr', review=binding, **self.merge)['mergeHead'], self.merged)
        self.assertFalse(binding)
        self.confirm.reset_mock()
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', review=binding, **self.merge)
        self.confirm.assert_not_called()
        self.assertEqual(len(self.mutations), 1)

    def test_matching_url_and_oids_do_not_transfer_a_review_to_another_repo_or_pr(self):
        for field in ('repository', 'pull request'):
            with self.subTest(field=field):
                binding = self.reviewed()
                if field == 'repository':
                    self.repo_id = self.row['headRepository']['id'] = self.row['baseRepository']['id'] = 'R_2'
                else:
                    self.row['id'] = 'PR_2'
                with self.assertRaises(ProjectError):
                    self.tool('github_merge_pr', review=binding, **self.merge)
                self.assertFalse(binding)
                self.assertFalse(self.mutations)

    def test_review_does_not_follow_changed_login_origin_branch_or_replaced_checkout(self):
        for change in ('login', 'origin', 'branch', 'metadata', 'folder'):
            with self.subTest(change=change):
                binding = self.reviewed()
                args = self.merge.copy()
                if change == 'login':
                    args['login'] = self.account = self.viewer = 'other'
                elif change == 'origin':
                    self.git('remote', 'set-url', 'origin', f'git@github.com:{self.target}.git')
                elif change == 'branch':
                    self.git('switch', '-c', 'feat/same-head')
                    self.row['headRefName'] = self.refs['head']['name'] = 'feat/same-head'
                elif change == 'metadata':
                    saved = self.home / 'old-metadata'
                    (self.root / '.git').rename(saved)
                    shutil.copytree(saved, self.root / '.git')
                else:
                    previous = self.home / 'old-root'
                    self.root.rename(previous)
                    self.root.mkdir()
                    for path in previous.iterdir():
                        path.rename(self.root / path.name)
                    self.project = Project(self.root).for_tools(git_setup=True)
                self.confirm.reset_mock()
                self.cli.reset_mock()
                with self.assertRaises(ProjectError):
                    self.tool('github_merge_pr', review=binding, **args)
                self.confirm.assert_not_called()
                self.cli.assert_not_called()
                self.assertFalse(binding)
                self.assertFalse(self.mutations)
                self.account = self.viewer = self.login

    def test_refusal_and_ineligible_or_withheld_review_never_leave_merge_authority(self):
        binding = self.reviewed()
        saved = deepcopy(binding)
        self.confirm.return_value = False
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', review=binding, **self.merge)
        self.confirm.return_value = True
        binding.update(saved)  # Restoring the same dictionary cannot replay a refusal.
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', review=binding, **self.merge)
        with patch.dict(self.row, mergeStateStatus='BLOCKED'):
            self.assertFalse(self.tool('github_review_pr', review=binding, **self.read)['ready'])
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', review=binding, **self.merge)

        def withhold(value):
            if isinstance(value, dict) and 'diff' in value:
                raise ProjectError('Withheld.')

        self.share.side_effect = withhold
        with self.assertRaisesRegex(ProjectError, 'Withheld'):
            self.tool('github_review_pr', review=binding, **self.read)
        self.assertFalse(binding)
        self.assertFalse(self.mutations)

    def test_unresolved_feedback_is_bounded_checked_and_always_blocks_merge(self):
        def thread(body, path='note.txt', resolved=False):
            return dict(isResolved=resolved, path=path, comments=connection(dict(body=body)))

        self.row.update(reviewThreads=connection(thread('Please test both versions.'), thread('password=fixture'),
                        thread('hidden message', '.env'), thread('resolved message', resolved=True)))
        result = self.tool('github_review_pr', **self.read)
        self.assertFalse(result['ready'])
        self.assertEqual(result['unresolved'], 3)
        self.assertIn('Please test both versions.', str(result['feedback']))
        self.assertNotRegex(str(result), r'password|hidden message|resolved message|\.env')
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', **self.merge)
        self.assertFalse(self.mutations)

    def test_merge_is_one_sha_pinned_squash_verified_against_remote_main(self):
        result = self.tool('github_merge_pr', **self.merge)
        self.assertEqual(set(result), {'mergeHead', 'number', 'url', 'head', 'base', 'message'})
        self.assertEqual((result['number'], result['url'], result['mergeHead'], result['head'], result['base']),
                         (12, self.url, self.merged, self.head, 'main'))
        self.confirm.assert_called_once()
        for value in (self.head, self.base, self.url, self.branch, self.login, 'main'):
            self.assertIn(value, '\n'.join(self.confirm.call_args.args))
        self.assertEqual(len(self.mutations), 1)
        self.assertEqual(self.mutations[0]['variables']['input'], dict(pullRequestId='PR_1',
                         expectedHeadOid=self.head, mergeMethod='SQUASH'))
        self.assertNotRegex(self.mutations[0]['query'].lower(), 'auto|admin|bypass|delete|force')
        self.assertIn('mergeCommit', self.queries[-1]['query'])
        self.assertIn('baseRef', self.queries[-1]['query'])
        self.assertEqual(self.git('rev-parse', 'main'), self.base)

    def test_only_explicitly_optional_skips_with_positive_ci_evidence_are_eligible(self):
        # Push-only jobs (e.g. release) are skipped on pull_request builds.
        skipped = dict(__typename='CheckRun', status='COMPLETED', conclusion='SKIPPED', isRequired=False)
        rollup = self.commit_status['statusCheckRollup']
        rollup['contexts'] = connection(*self.checks['nodes'], skipped)
        status = self.tool('github_pr_status', **self.read)
        self.assertIs(status['ready'], True, status)
        self.assertEqual(status['checks'], dict(state='SUCCESS', total=3, passed=2, skipped=1))
        self.assertIn('isRequired(pullRequestNumber:$number)', self.queries[-1]['query'])
        for check in (dict(skipped, isRequired=True), dict(skipped, isRequired=None),
                      dict(skipped, conclusion='FAILURE'), dict(skipped, status='QUEUED')):
            rollup['contexts'] = connection(*self.checks['nodes'], check)
            self.assertFalse(self.tool('github_pr_status', **self.read)['ready'])
        rollup['contexts'] = connection(skipped)
        self.assertFalse(self.tool('github_pr_status', **self.read)['ready'])
        self.assertFalse(self.mutations)

    def test_unknown_absent_partial_failed_and_stale_ci_or_missing_reviews_never_merge(self):
        self.assertTrue(self.tool('github_pr_status', **self.read)['ready'])
        for target, key, value in [
                (self.commit_status, 'oid', self.base), (self.commit_status, 'statusCheckRollup', None),
                (self.commit_status['statusCheckRollup'], 'state', 'PENDING'),
                (self.commit_status['statusCheckRollup'], 'contexts', connection()),
                (self.checks['pageInfo'], 'hasNextPage', True), (self.checks, 'totalCount', 3),
                (self.checks['nodes'][0], 'status', 'IN_PROGRESS'), (self.checks['nodes'][0], 'conclusion', 'SKIPPED'),
                (self.checks['nodes'][1], 'state', 'FAILURE'), (self.checks['nodes'][0], '__typename', 'Unexpected'),
                (self.row, 'isDraft', True), (self.row, 'state', 'CLOSED'), (self.row, 'mergeStateStatus', 'UNKNOWN'),
                (self.row, 'mergeable', 'CONFLICTING'), (self.row, 'autoMergeRequest', {'enabledAt': 'before'}),
                (self.row, 'reviewDecision', 'REVIEW_REQUIRED'), (self.row, 'reviewDecision', 'CHANGES_REQUESTED'),
                (self.row, 'reviewDecision', None), (self.row, 'latestOpinionatedReviews', connection()),
                (self.opinion, 'state', 'CHANGES_REQUESTED'), (self.opinion['commit'], 'oid', self.base),
                (self.rule, 'requiredApprovingReviewCount', 2), (self.row['reviewThreads']['pageInfo'], 'hasNextPage', True)]:
            with self.subTest(key=key, value=value), patch.dict(target, {key: value}):
                status = self.tool('github_pr_status', **self.read)
                self.assertIs(status['ready'], False)
                self.assertTrue(status['reason'])
                with self.assertRaises(ProjectError):
                    self.tool('github_merge_pr', **self.merge)
                self.assertFalse(self.mutations)
        self.row.update(reviewDecision=None, latestOpinionatedReviews=connection())
        self.row['baseRef']['branchProtectionRule'] = None
        self.assertTrue(self.tool('github_pr_status', **self.read)['ready'])

    def test_remote_scope_mismatch_or_gate_change_after_decision_never_merges(self):
        for key, value in [('isCrossRepository', True), ('headRepository', dict(id='other')),
                           ('url', self.url + '?private'), ('headRefName', 'feat/other'), ('headRefOid', self.base),
                           ('baseRefOid', 'c' * 40), ('baseRefName', 'release'), ('headRef', self.refs['base']),
                           ('baseRef', self.refs['head']), ('state', 'MERGED')]:
            with self.subTest(key=key), patch.dict(self.row, {key: value}), self.assertRaises(ProjectError):
                self.tool('github_merge_pr', **self.merge)
        self.confirm.side_effect = lambda *_: self.row.update(mergeStateStatus='BLOCKED') or True
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', **self.merge)
        self.assertFalse(self.mutations)

    def test_no_mutation_on_stop_dirty_editor_account_or_checkout_change_during_query(self):
        for callback in (self.stopped.set, lambda: setattr(self, 'account', 'other'),
                         lambda: (self.root / 'late').write_text('uncommitted'),
                         lambda: self.git('switch', 'main')):
            self.after_query = callback
            with self.assertRaises(ProjectError):
                self.tool('github_merge_pr', **self.merge)
            self.stopped.clear()
            self.account = self.login
            (self.root / 'late').unlink(missing_ok=True)
            self.assertFalse(self.mutations)

    def test_mismatched_merge_main_readback_is_uncertain_and_never_retried(self):
        self.after_mutation = lambda: self.row['baseRef']['target'].update(oid=self.base)
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', **self.merge)
        self.assertEqual(len(self.mutations), 1)

    def test_squash_receipt_must_represent_a_new_main_commit(self):
        self.merged = self.head
        with self.assertRaises(ProjectError):
            self.tool('github_merge_pr', **self.merge)
        self.assertEqual(len(self.mutations), 1)

    def test_no_blocking_journal_poll_after_final_account_check(self):
        from devtonic_suite.workspace import _WorkerStop

        account_checked = False

        def run(*args, **kwargs):
            nonlocal account_checked
            reply = self.run_gh(*args, **kwargs)
            if self.queries and args[:2] == ('auth', 'status'):
                account_checked = True
            return reply

        def journal():
            if account_checked and not self.mutations:
                self.account = 'other'

        self.cli.side_effect = run
        self.stopped = _WorkerStop(journal)
        result = self.tool('github_merge_pr', **self.merge)
        self.assertEqual(self.account, self.login)
        self.assertEqual(result['mergeHead'], self.merged)

    def test_review_refuses_changed_live_base_and_redacted_blob(self):
        self.row['baseRefOid'] = self.row['baseRef']['target']['oid'] = 'c' * 40
        with self.assertRaises(ProjectError):
            self.tool('github_review_pr', **self.read)
        self.assertFalse(self.tool('github_pr_status', **self.read)['ready'])
        self.row['baseRefOid'] = self.row['baseRef']['target']['oid'] = self.base
        self.confirm.reset_mock()

        def privacy(value):
            if value == 'first\n':
                raise ProjectError('Withheld.')

        self.share.side_effect = privacy
        with self.assertRaises(ProjectError):
            self.tool('github_review_pr', **self.read)
        self.confirm.assert_not_called()

    def test_no_github_or_sharing_before_explicit_consent_or_on_invalid_input(self):
        for name, args in [('github_review_pr', self.read), ('github_pr_status', self.read),
                           ('github_create_pr', self.create), ('github_merge_pr', self.merge)]:
            for bad in [dict(base='other'), dict(login='--help'), dict(admin=True), dict(head=self.base),
                        dict(number=True), dict(baseHead='0' * 40)]:
                with self.assertRaises(ProjectError):
                    self.tool(name, **{**args, **bad})
            self.confirm.assert_not_called()
            self.confirm.return_value = 1
            with self.assertRaises(ProjectError):
                self.tool(name, **args)
            self.confirm.assert_called_once()
            self.confirm.reset_mock()
        self.cli.assert_not_called()

    def test_private_hidden_binary_and_oversized_patches_never_share_partial_content(self):
        for path, text in [('note.txt', 'password=fixture'), ('note.txt', '\0binary'), ('note.txt', 'z' * 150000),
                           ('.env', 'concealed')]:
            head = self.commit(text, path)
            self.row['headRefOid'] = self.refs['head']['target']['oid'] = self.commit_status['oid'] = head
            with self.subTest(path=path), self.assertRaises(ProjectError) as failure:
                self.tool('github_review_pr', **dict(self.read, head=head))
            self.assertNotIn(text, str(failure.exception))
        self.confirm.assert_not_called()
        self.cli.assert_not_called()

    def test_provider_fault_is_fixed_text_with_no_raw_response(self):
        self.cli.side_effect = RuntimeError('private diagnostic')
        with self.assertRaises(ProjectError) as failure:
            self.tool('github_pr_status', **self.read)
        self.assertNotIn('private diagnostic', str(failure.exception))
