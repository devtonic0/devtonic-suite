"""Exercise the whole managed worker path against real Git and a file-only GitHub fixture."""
from copy import deepcopy
from pathlib import Path
import shutil
import sys
from time import sleep
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from devtonic_suite import git_github, git_sync, home, project_command, worker_runner
from devtonic_suite.project import Project
from devtonic_suite.worker_store import WorkerStore
from test_git_workflow import Checkout, connection


class StageIntegrationTests(Checkout):
    target = 'fixture-org/example'
    login = 'fixture'

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        for checkout in (self.root, self.peer):
            self.git('config', 'core.autocrlf', 'false', cwd=checkout)
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        (self.home / '.gitconfig').write_bytes(b'[user]\nname = Fixture\nemail = demo@example.invalid\n')
        url = f'https://github.com/{self.target}.git'
        self.git('remote', 'set-url', 'origin', url)
        # Keep origin validation and all Git calls. Replace the transport for
        # this single fake URL with the local bare repo. Nothing can use HTTPS.
        original = git_sync._Remote.call
        def local(remote, *args, **kwargs):
            remote.env['GIT_ALLOW_PROTOCOL'] = 'file'
            if args[0] in ('ls-remote', 'fetch', 'push'):
                args = ('-c', f'url.{self.origin.as_posix()}.insteadOf={url}', *args)
            return original(remote, *args, **kwargs)
        self.enterContext(patch.object(git_sync._Remote, 'call', local))
        self.enterContext(patch.object(git_github, '_executable', return_value=Path(shutil.which('git'))))
        self.enterContext(patch.object(git_github._GitHub, 'run', side_effect=self.github))
        self.enterContext(patch('devtonic_suite.connections.runtime_provider', return_value='local'))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=lambda s, **kw: s),
                          'devtonic_suite.studio_agent': NS(StudioSession=self.session, LessonSession=self.review)}))
        self.pr = None
        self.published = []
        self.merged = []
        self.inspected = []
        self.problems = []
        self.store = WorkerStore(Project(self.root))

    def tip(self, ref):
        return self.git('rev-parse', ref, cwd=self.origin)

    def github(self, *args, packet=None):
        if args[:2] == ('auth', 'status'):
            return [dict(login=self.login, active=True, state='success')]
        query, variables = packet['query'], packet['variables']
        branch = self.git('branch', '--show-current')
        base, head = self.tip('main'), self.tip(branch)
        if 'createPullRequest' in query:
            data = variables['input']
            number = len(self.published) + 1
            self.published.append((branch, head, data['body']))
            self.pr = dict(id=f'PR_{number}', number=number, state='OPEN', title=data['title'],
                           url=f'https://github.com/{self.target}/pull/{number}', isDraft=False, body=data['body'],
                           author={'login': self.login}, baseRepository={'id': 'R_1'}, headRepository={'id': 'R_1'},
                           isCrossRepository=False, baseRefName='main', headRefName=branch, baseRefOid=base,
                           autoMergeRequest=None, mergeable='MERGEABLE', mergeStateStatus='CLEAN', reviewDecision=None,
                           latestOpinionatedReviews=connection(), reviewThreads=connection())
            result = {'createPullRequest': {'pullRequest': self.pr}}
        elif 'mergePullRequest' in query:
            self.assertEqual(variables['input']['expectedHeadOid'], head)
            self.assertEqual(self.inspected[-1], head)
            self.git('fetch', 'origin', cwd=self.peer)
            self.git('merge', '--squash', 'origin/' + branch, cwd=self.peer)
            self.git('commit', '-qm', 'Squashed fixture', cwd=self.peer)
            self.git('push', 'origin', 'main', cwd=self.peer)
            merged = self.tip('main')
            self.merged.append(merged)
            self.pr.update(state='MERGED', merged=True, mergeCommit=dict(oid=merged, parents=connection({'oid': base}),
                           tree={'oid': self.tip('main^{tree}')}))
            result = {'mergePullRequest': {'pullRequest': self.pr}}
        else:
            refs = dict(head=dict(name=branch, target={'oid': head}), base=dict(name='main', target={'oid': base}))
            if 'number' in variables:
                checks = connection(dict(__typename='CheckRun', status='COMPLETED', conclusion='SUCCESS'))
                commit = dict(oid=head, statusCheckRollup=dict(state='SUCCESS', contexts=checks))
                self.pr.update(headRefOid=head, headRef=refs['head'], baseRef=dict(refs['base'], branchProtectionRule=None),
                               commits={'nodes': [{'commit': commit}]})
            result = dict(viewer={'login': self.login}, repository=dict(id='R_1', nameWithOwner=self.target,
                          pullRequest=self.pr, **refs))
        return {'data': deepcopy(result)}

    def session(self, **kwargs):
        def work(prompt):
            try:
                self.assertNotEqual(self.git('branch', '--show-current'), 'main')
                if self.merged:
                    self.assertEqual(self.git('rev-parse', 'HEAD'), self.merged[-1])
                text = 'corrected' if 'Review corrections only' in prompt else f'change {len(self.merged) + 1}'
                (self.root / 'note.txt').write_bytes((text + '\n').encode())
                if self.queue:
                    key = ('01-baseline', '02-second')[len(self.merged)]
                    self.assertIn('## ' + key + ':', prompt)
                    report = self.root / f'docs/chain/status/repair-{key}.md'
                    report.write_text('STATUS: DONE\n' + text + '\n')
                return f'STATUS: DONE\nUpdated the note to {text}. Verified the saved text.'
            except Exception as error:
                self.problems.append(error)
                raise
        return Mock(ask=Mock(side_effect=work))

    def review(self, **kwargs):
        def inspect(prompt):
            self.inspected.append(self.git('rev-parse', 'HEAD'))
            if len(self.inspected) == 1:
                return '{"passed":false,"findings":["Correct the first note."]}'
            return '{"passed":true,"findings":[]}'
        return Mock(ask=Mock(side_effect=inspect))

    def test_gate_receipts_must_be_untracked_and_ignored_before_managed_queue_work(self):
        from devtonic_suite.worker_queue import check_delivery_receipt
        from devtonic_suite.project import ProjectError
        path = self.root / 'docs/chain/status/repair-01-example.md.gate'
        path.parent.mkdir(parents=True)
        with self.assertRaisesRegex(ProjectError, 'ignore'):
            check_delivery_receipt(self.project, '01-example')
        self.commit('docs/chain/status/*.md.gate', '.gitignore')
        check_delivery_receipt(self.project, '01-example')
        path.write_bytes(b'1' * 64)
        check_delivery_receipt(self.project, '01-example')
        self.git('add', '-f', '--', 'docs/chain/status/repair-01-example.md.gate')
        with self.assertRaisesRegex(ProjectError, 'ignore'):
            check_delivery_receipt(self.project, '01-example')

    def test_two_stages_with_repair_and_real_squash_fast_forward(self):
        self.exercise(['Change the note', 'Change it again'])
        self.assertTrue(all(c.args[0] == 'git_setup' for c in self.confirm.call_args_list))

    def prepare_queue(self):
        if sys.platform not in ('linux', 'darwin') or not all(
                shutil.which(s, path=project_command._PATH) for s in ('bash', 'node')):
            self.skipTest('requires POSIX Bash and Node')
        from test_worker_gate import _GATE, _SELECTOR
        status = self.root / 'docs/chain/status'
        status.mkdir(parents=True)
        (self.root / 'scripts/chain').mkdir(parents=True)
        (self.root / 'scripts/chain/queue.mjs').write_text(_SELECTOR)
        (self.root / 'scripts/gate.sh').write_text(_GATE)
        self.git('add', '--', 'scripts/chain/queue.mjs', 'scripts/gate.sh')
        self.commit('docs/chain/status/*.md.gate', '.gitignore')
        self.git('push', str(self.origin), 'main')
        self.git('fetch', str(self.origin), 'main:refs/remotes/origin/main')
        self.git('pull', '--ff-only', 'origin', 'main', cwd=self.peer)
        return status

    def test_saved_queue_publishes_reports_but_never_gate_receipts(self):
        status = self.prepare_queue()
        sibling = self.home / 'another checkout'
        head = self.git('rev-parse', 'HEAD')
        self.git('worktree', 'add', '-b', 'elsewhere', str(sibling), 'HEAD')
        (sibling / 'note.txt').write_bytes(b'work in progress\n')
        self.exercise(None)
        self.assertEqual(self.git('rev-parse', 'HEAD', cwd=sibling), head)
        self.assertEqual((sibling / 'note.txt').read_bytes(), b'work in progress\n')
        self.assertEqual(sum(c.args[0] == 'gate' for c in self.confirm.call_args_list), 2)
        self.assertEqual(len(list(status.glob('*.gate'))), 2)
        self.assertEqual(self.git('ls-files', '--', 'docs/chain/status').splitlines(), [
            'docs/chain/status/repair-01-baseline.md', 'docs/chain/status/repair-02-second.md'])
        for head in self.merged:
            self.assertNotIn('.md.gate', self.git('ls-tree', '-r', '--name-only', head))

    def test_receipt_invalidated_during_native_confirmation_prevents_remote_merge(self):
        status = self.prepare_queue()
        base = self.tip('main')
        invalidated = []

        def decide(kind, summary, detail):
            if kind == 'git_setup' and 'squash-merge' in summary:
                (status / 'repair-01-baseline.md.gate').unlink()
                invalidated.append(True)
            return True

        self.confirm.side_effect = decide
        row = self.run_chain(None)
        self.assertEqual(invalidated, [True])
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assertFalse(self.merged)
        self.assertEqual(self.tip('main'), base)

    def run_chain(self, steps):
        self.queue = steps is None
        run = self.store.reserve('custom', 'demo', steps)
        def pause(delay):
            if self.store.rows()[0]['status'] == 'gate':
                self.store.control(run, 'stop')  # Never leave CI waiting for an operator.
            sleep(.01)
        with patch.object(worker_runner, 'sleep', pause):
            worker_runner.execute(self.store, run, steps, self.confirm, route=['custom', 'demo'],
                                  desktop_commands=True, steerable=True, workflow=True, effort='high')
        if self.problems:
            raise self.problems[0]
        return self.store.rows()[0]

    def exercise(self, steps):
        row = self.run_chain(steps)
        self.assertEqual(row['status'], 'done', row['detail'])
        self.assertEqual(len(self.published), 2)
        self.assertEqual(len(self.merged), 2)
        self.assertEqual(len(set(self.inspected)), 3)
        self.assertEqual(len({branch for branch, _, _ in self.published}), 2)
        self.assertIn('Verified the saved text.', self.published[0][2])
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.tip('main'))
        self.assertEqual(self.git('rev-parse', 'HEAD^'), self.merged[0])
        self.assertEqual(self.git('show', 'HEAD^:note.txt'), 'corrected')
        self.assertEqual(self.git('show', 'HEAD:note.txt'), 'change 2')
        self.assertEqual(self.git('status', '--porcelain'), '')
