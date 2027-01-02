"""Managed stages: real isolated status, index and commits; no GitHub or network."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import devtonic_suite
from devtonic_suite import git_github, git_repository, git_setup, git_sync
from devtonic_suite.project import Project, ProjectError, _local_stop
from devtonic_suite.workspace import _WorkerStop


_RUN = 'ab' * 16
_URL = 'https://github.com/fixture-org/sample/pull/5'
_ANSWER = 'Handle empty input.\nChecks: python -m unittest test_input passed.'


@unittest.skipUnless(shutil.which('git'), 'needs local Git')
class Checkout(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'WINDIR') if k in os.environ}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), HERMES_HOME=str(self.home / 'profile'),
                   TMPDIR=str(self.home), TMP=str(self.home), TEMP=str(self.home), GIT_ALLOW_PROTOCOL='',
                   GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'sample'
        self.root.mkdir()
        self.file = self.root / 'app.py'
        self.git('init', '--template=', '--initial-branch=main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('remote', 'add', 'origin', 'https://github.com/fixture-org/sample.git')
        self.file.write_bytes(b'print(1)\n')
        self.git('add', '--', 'app.py')
        self.git('commit', '-qm', 'First')
        self.base = self.remote = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        self.project = Project(self.root)
        self.approve = Mock(return_value=True)
        self.check = Mock(return_value=None)
        self.share = Mock(return_value=None)
        self.gh = Mock()
        self.gh.accounts.return_value = 'fixture', ['fixture'], {'fixture'}
        exe = self.home / 'gh'
        exe.touch(mode=0o700)
        self.enterContext(patch.object(git_github, '_executable', return_value=exe))
        self.enterContext(patch.object(git_github, '_GitHub', return_value=self.gh))
        self.delivery = self.new()

    def git(self, *args):
        raw = subprocess.check_output(['git', *args], cwd=self.root, timeout=10, stderr=subprocess.PIPE)
        return raw.decode().strip()

    def new(self, run=_RUN, index=1, **options):
        from devtonic_suite.stage_delivery import Delivery
        return Delivery(self.project, run, index, self.approve, self.check, self.share, **options)

    def tracked_binary(self):
        image = self.root / 'icon.png'
        image.write_bytes(b'\0image')
        self.git('add', '--', image.name)
        self.git('commit', '-qm', 'Add an asset')
        self.base = self.remote = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        return image


class StageDeliveryTests(Checkout):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(git_sync._Remote, 'call', side_effect=AssertionError('No transport')))
        self.enterContext(patch.object(git_sync._Remote, 'check_origin'))
        self.tip = self.enterContext(patch.object(git_sync._Remote, 'tip', autospec=True, side_effect=self.remote_tip))
        self.enterContext(patch.object(devtonic_suite, 'git_workflow', SimpleNamespace(perform=self.workflow),
                                       create=True))
        self.setup_perform = git_setup.perform
        self.setup = self.enterContext(patch.object(git_setup, 'perform', wraps=self.setup_perform))
        self.operations = []
        self.responses = {}
        self.ready = True
        self.pull_identity = ('R_1', 'PR_1')
        self.binding = None

    def remote_tip(self, remote):
        return self.remote if remote.branch == 'main' else self.pushed

    def workflow(self, project, name, args, confirm, stopped, check_share, *, review=None, stage_start=False):
        # Double only the new workflow adapter. Every returned checkout is real.
        self.assertIs(stage_start, name == 'git_create_branch')
        self.assertEqual(project.root, self.root)
        self.assertEqual(args['head'], self.git('rev-parse', 'HEAD'))
        detail = self.git('diff', self.base, self.pushed) if name == 'github_review_pr' else 'Fixture action'
        self.assertIs(confirm(name, detail), True)
        self.assertFalse(stopped.is_set_now())
        self.operations.append((name, args))
        if name == 'git_create_branch':
            self.assertEqual(self.git('branch', '--show-current'), 'main')
            self.assertEqual(set(args), {'branch', 'head'})
            if self.remote != args['head']:
                raise ProjectError('Start from synced main.')
            self.branch = args['branch']
            self.git('switch', '-c', self.branch)
        elif name == 'git_switch_branch':
            self.assertEqual(args, dict(branch='main', head=self.pushed))
            self.git('switch', 'main')
        elif name == 'git_pull':
            self.assertEqual(args, dict(branch='main', head=self.base))
            self.git('merge', '--ff-only', self.remote)
            self.git('update-ref', 'refs/remotes/origin/main', self.remote)
        elif name == 'git_push':
            self.assertEqual(args, dict(branch=self.branch, head=self.git('rev-parse', 'HEAD')))
            self.pushed = args['head']
            self.git('update-ref', 'refs/remotes/origin/' + self.branch, self.pushed)
            self.git('branch', '--set-upstream-to=origin/' + self.branch)
        else:
            common = dict(login='fixture', head=self.pushed, base='main')
            result = dict(number=5, url=_URL, head=self.pushed, base='main', message='Verified')
            if name == 'github_create_pr':
                self.assertEqual(args, dict(common, title=args['title'], body=args['body']))
            elif name == 'github_review_pr':
                self.assertEqual(review, {})
                self.assertIsNot(review, self.binding)
                self.binding = review
                review['receipt'] = SimpleNamespace(remote=self.pull_identity)
                self.assertEqual(args, dict(common, number=5))
                result.update(branch=self.branch, ready=self.ready, reason='' if self.ready else 'Waiting for CI',
                              state='OPEN', baseHead=self.base, diff=self.git('diff', self.base, self.pushed))
            elif name == 'github_merge_pr':
                self.assertIs(review, self.binding)
                self.assertEqual(review.pop('receipt').remote, self.pull_identity)
                self.assertEqual(args, dict(common, number=5, baseHead=self.base))
                tree = self.git('rev-parse', self.pushed + '^{tree}')
                self.remote = self.git('commit-tree', tree, '-p', self.base, '-m', 'Squash')
                result['mergeHead'] = self.remote
            else:
                self.fail('Unexpected workflow action')
            return dict(result, **self.responses.get(name, {}))
        result = dict(branch=self.git('branch', '--show-current'), head=self.git('rev-parse', 'HEAD'),
                      message='Verified')
        return dict(result, **self.responses.get(name, {}))

    def start(self):
        self.assertEqual(self.delivery.url, '')
        self.assertIsNone(self.delivery.begin())
        self.assertTrue(git_repository.valid_branch(self.branch))
        self.assertTrue(self.branch.startswith('feat/'))
        self.assertNotIn(_RUN, self.branch)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.file.write_bytes(b'print(2)\n')

    def publish(self):
        self.start()
        self.assertIsNone(self.delivery.publish(_ANSWER))
        self.assertEqual(self.delivery.url, _URL)

    def names(self):
        return [name for name, _ in self.operations]

    def test_managed_stage_reviews_exact_patch_and_handoff_then_returns_synced_main(self):
        self.start()
        (self.root / 'new file.txt').write_bytes(b'new text\n')
        self.delivery.publish(_ANSWER)
        self.assertEqual(self.delivery.url, _URL)
        self.assertEqual(self.git('rev-parse', 'HEAD^'), self.base)
        changed = self.git('diff', '--name-only', self.base, self.pushed).splitlines()
        self.assertEqual(changed, ['app.py', 'new file.txt'])
        calls = [(c.args[1], c.args[2]) for c in self.setup.call_args_list]
        self.assertIn(('git_status', {}), calls)
        self.assertIn(('git_stage', {'paths': ['app.py', 'new file.txt']}), calls)
        self.assertEqual(sum(n == 'git_commit' for n, _ in calls), 1)
        self.assertNotIn(_ANSWER, self.git('log', '-1', '--format=%B'))
        prompts = [call.args for call in self.approve.call_args_list]
        reviewed = [detail for _, _, detail in prompts if '+print(2)' in detail]
        self.assertEqual(len(reviewed), 2)
        for detail in reviewed:
            for value in (self.branch, self.base, '-print(1)', 'new file.txt', '+new text'):
                self.assertIn(value, detail)
        create = self.operations[-1][1]
        self.assertIn('worker reported checks', create['body'].lower())
        self.assertIn('Handle empty input.', create['body'])
        self.assertIn('python -m unittest test_input passed.', create['body'])
        for field in ('title', 'body'):
            self.assertIn(create[field], prompts[-1][2])
        self.assertIn(self.pushed, prompts[-1][2])
        self.ready = False
        first = self.delivery.inspect()
        self.assertIs(first['ready'], False)
        self.assertEqual(first['reason'], 'Waiting for CI')
        self.assertIn('+print(2)', first['diff'])
        self.ready = True
        reviewed = self.delivery.inspect()
        self.assertEqual((reviewed['baseHead'], reviewed['head']), (self.base, self.pushed))
        merged = self.delivery.finish(reviewed)
        self.assertNotEqual(merged, self.pushed)
        self.assertEqual(merged, self.remote)
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        self.assertEqual(self.git('rev-parse', 'HEAD'), merged)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.names(), ['git_create_branch', 'git_push', 'github_create_pr', 'github_review_pr',
                                        'github_review_pr', 'github_merge_pr', 'git_switch_branch', 'git_pull'])
        self.assertEqual({c.args[0] for c in self.approve.call_args_list}, {'git_setup'})
        self.assertTrue(self.check.called)
        self.assertTrue(self.share.called)
        self.assertFalse(self.project._git_setup)
        previous = self.branch
        self.new(index=2).begin()
        self.assertNotEqual(previous, self.branch)
        self.assertEqual(self.git('rev-parse', 'HEAD'), merged)

    def test_one_reviewed_revision_reuses_the_pr_and_pins_the_new_tip(self):
        self.publish()
        old = self.delivery.inspect()
        self.file.write_bytes(b'print(3)\n')
        self.approve.reset_mock()
        self.assertIsNone(self.delivery.revise('Corrected the empty case. Rechecked test_input.'))
        self.assertEqual(self.git('rev-parse', 'HEAD^'), old['head'])
        self.assertNotEqual(self.pushed, old['head'])
        self.assertEqual(self.delivery.url, _URL)
        self.assertEqual(self.names().count('github_create_pr'), 1)
        self.assertEqual(self.names().count('git_push'), 2)
        self.assertEqual(sum('+print(3)' in c.args[2] for c in self.approve.call_args_list), 2)
        latest = self.delivery.inspect()
        self.assertEqual(latest['head'], self.pushed)
        self.assertIn('+print(3)', latest['diff'])
        self.assertEqual(self.delivery.finish(latest), self.remote)
        self.assertEqual(self.file.read_bytes(), b'print(3)\n')

    def test_moved_remote_refuses_revision_before_staging(self):
        self.publish()
        reviewed = self.delivery.inspect()
        self.file.write_bytes(b'print(3)\n')
        self.pushed = 'e' * 40
        with self.assertRaises(ProjectError):
            self.delivery.revise('Retested the change.')
        self.assertEqual(self.git('rev-parse', 'HEAD'), reviewed['head'])
        self.assertFalse(self.git('diff', '--cached'))
        self.assertEqual(self.names().count('git_push'), 1)

    def test_no_start_with_invalid_identity_dirty_main_or_wrong_origin(self):
        for run, index in [(_RUN.upper(), 1), (_RUN[:-1], 1), (_RUN, False), (_RUN, 0), (_RUN, 33)]:
            with self.subTest(index=index), self.assertRaises(ProjectError):
                self.new(run, index)
        hidden = self.root / '.env'
        hidden.write_bytes(b'withheld\n')
        with self.assertRaises(ProjectError):
            self.new().begin()
        hidden.unlink()
        self.git('switch', '-c', 'different')
        with self.assertRaises(ProjectError):
            self.new().begin()
        self.git('switch', 'main')
        self.git('remote', 'set-url', 'origin', 'https://github.com.example.org/fixture-org/sample.git')
        with self.assertRaises(ProjectError):
            self.new().begin()
        self.approve.assert_not_called()
        self.gh.accounts.assert_not_called()
        self.assertFalse(self.operations)

    def test_no_remote_or_mutation_on_false_truthy_or_unavailable_decision(self):
        for value in (False, None, 1):
            self.approve.return_value = value
            with self.assertRaises(ProjectError):
                self.new().begin()
        self.gh.accounts.assert_not_called()
        self.approve.side_effect = RuntimeError('private diagnostic')
        with self.assertRaises(ProjectError) as failed:
            self.delivery.begin()
        self.assertNotIn('private diagnostic', str(failed.exception))
        self.assertFalse(self.operations)
        self.tip.assert_not_called()

    def test_stale_tracking_main_blocks_before_branch_and_before_merge(self):
        old = self.base
        self.file.write_bytes(b'print(0)\n')
        self.git('commit', '-qam', 'Published through another route')
        self.base = self.remote = self.git('rev-parse', 'main')
        self.assertEqual(self.git('rev-parse', 'origin/main'), old)
        with self.assertRaisesRegex(ProjectError, '(?i)fetch'):
            self.new().begin()
        self.approve.assert_not_called()
        self.assertFalse(self.operations)
        self.assertEqual(self.git('branch', '--show-current'), 'main')

        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        self.publish()
        reviewed = self.delivery.inspect()
        self.git('update-ref', 'refs/remotes/origin/main', old)
        self.approve.reset_mock()
        with self.assertRaisesRegex(ProjectError, '(?i)fetch'):
            self.delivery.finish(reviewed)
        self.approve.assert_not_called()
        self.assertNotIn('github_merge_pr', self.names())
        self.assertEqual(self.remote, self.base)

    def test_missing_tracking_main_is_allowed_until_verified_pull(self):
        self.git('update-ref', '-d', 'refs/remotes/origin/main')
        self.publish()
        self.assertEqual(self.delivery.finish(self.delivery.inspect()), self.remote)
        self.assertEqual(self.git('rev-parse', 'origin/main'), self.remote)

    def test_no_empty_pr_or_claimed_success_when_main_is_ahead(self):
        self.remote = 'a' * 40
        with self.assertRaises(ProjectError):
            self.new().begin()
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        self.remote = self.base
        self.delivery.begin()
        with self.assertRaisesRegex(ProjectError, 'No changes'):
            self.delivery.publish(_ANSWER)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertNotIn('git_push', self.names())
        self.assertEqual(self.delivery.url, '')

    def test_omitted_tracked_binary_change_still_blocks_the_text_edit(self):
        image = self.tracked_binary()
        self.start()
        self.approve.reset_mock()
        image.write_bytes(b'\0changed')
        with self.assertRaises(ProjectError):
            self.delivery.publish(_ANSWER)
        self.approve.assert_not_called()
        self.assertFalse(self.git('diff', '--cached', '--name-only'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)

    def test_unverifiable_submodule_is_not_treated_as_an_unchanged_binary(self):
        self.git('update-index', '--add', '--cacheinfo', '160000', self.base, 'nested')
        self.git('commit', '-qm', 'Add a gitlink')
        self.base = self.remote = self.git('rev-parse', 'HEAD')
        with self.assertRaises(ProjectError):
            self.delivery.begin()
        self.approve.assert_not_called()

    def test_no_staging_hidden_private_incomplete_or_prestaged_work(self):
        for name in ('hidden', 'binary', 'secret', 'protected', 'overlong', 'staged', 'limited'):
            with self.subTest(name=name):
                self.delivery = self.new(index=1 + len(self.operations))
                self.start()
                self.approve.reset_mock()
                other = self.root / {'hidden': '.env', 'protected': 'unrelated.gate'}.get(name, 'other.txt')
                other.write_bytes({'binary': b'\0binary', 'secret': b'password=fixture',
                                   'overlong': b'line\n' * 4000}.get(name, b'unrelated\n'))
                if name == 'staged':
                    self.git('add', '--', 'other.txt')
                if name == 'limited':
                    for i in range(201):
                        (self.root / f'f-{i}').touch()
                before = self.git('diff', '--cached', '--name-only')
                with self.assertRaises(ProjectError):
                    self.delivery.publish(_ANSWER)
                self.assertEqual(self.git('diff', '--cached', '--name-only'), before)
                self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
                self.approve.assert_not_called()
                if name == 'staged':
                    self.git('restore', '--staged', '--', 'other.txt')
                other.unlink()
                self.file.write_bytes(b'print(1)\n')
                self.git('switch', 'main')
        self.assertNotIn('git_push', self.names())

    def test_handoff_and_entire_checked_pr_payload_must_pass_privacy_before_write(self):
        for answer in ['password=fixture', 'safe\nwithheld fixture', 'control\u202e', 'x' * 4001, _ANSWER]:
            with self.subTest(answer=answer[:12]):
                self.delivery = self.new(index=1 + len(self.operations))
                self.start()
                self.approve.reset_mock()

                def privacy(value):
                    if 'withheld fixture' in str(value) or isinstance(value, dict) and 'body' in value:
                        raise ProjectError('Withheld.')

                self.share.side_effect = privacy
                with self.assertRaises(ProjectError):
                    self.delivery.publish(answer)
                self.assertFalse(self.git('diff', '--cached'))
                self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
                self.approve.assert_not_called()
                self.file.write_bytes(b'print(1)\n')
                self.git('switch', 'main')
        self.assertNotIn('git_push', self.names())

    def test_late_extra_hidden_file_during_stage_decision_does_not_touch_index(self):
        self.start()
        self.approve.side_effect = lambda *_: (self.root / '.env').touch() or True
        with self.assertRaises(ProjectError):
            self.delivery.publish(_ANSWER)
        self.assertFalse(self.git('diff', '--cached'))
        self.assertEqual(self.names(), ['git_create_branch'])

    def test_worker_or_external_commit_is_not_an_eligible_parent(self):
        self.start()
        self.git('commit', '-qam', 'Unreviewed change')
        self.file.write_bytes(b'print(3)\n')
        self.approve.reset_mock()
        with self.assertRaises(ProjectError):
            self.delivery.publish(_ANSWER)
        self.approve.assert_not_called()
        self.assertFalse(self.git('diff', '--cached'))
        self.assertEqual(self.names(), ['git_create_branch'])

    def test_late_same_path_replacement_after_staging_cannot_be_committed(self):
        self.start()

        def replace(project, name, *args):
            result = self.setup_perform(project, name, *args)
            if name == 'git_stage':
                self.file.write_bytes(b'print(4)\n')
                self.git('add', '--', 'app.py')
            return result

        self.setup.side_effect = replace
        with self.assertRaises(ProjectError):
            self.delivery.publish(_ANSWER)
        self.assertEqual(self.git('show', ':app.py'), 'print(4)')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertNotIn('git_push', self.names())

    def test_late_work_during_final_commit_check_blocks_publication(self):
        self.start()
        commit = git_repository._commit

        def race(*args):
            oid = commit(*args)
            self.check.side_effect = lambda: (self.root / 'late.txt').touch()
            return oid

        with patch.object(git_repository, '_commit', side_effect=race), self.assertRaises(ProjectError):
            self.delivery.publish(_ANSWER)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertNotIn('git_push', self.names())

    def test_declined_commit_keeps_reviewed_index_and_cannot_be_retried(self):
        self.start()
        self.approve.reset_mock()
        self.approve.side_effect = [True, False]
        for _ in range(2):
            with self.assertRaises(ProjectError):
                self.delivery.publish(_ANSWER)
        self.assertEqual(self.approve.call_count, 2)
        self.assertEqual(self.git('show', ':app.py'), 'print(2)')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertEqual(self.names(), ['git_create_branch'])

    def test_external_stop_prevents_start_even_before_the_first_poll(self):
        for stop in (Event(), _WorkerStop(self.check)):
            stop.set()
            with self.assertRaisesRegex(ProjectError, 'stopped'):
                self.new(stop_event=stop).begin()
        self.check.assert_not_called()
        self.approve.assert_not_called()

    def test_external_stop_at_final_index_or_ref_publication_is_local_only(self):
        for action in ('stage', 'commit'):
            with self.subTest(action=action):
                stop = _WorkerStop(self.check) if action == 'stage' else Event()
                self.delivery = self.new(index=1 + len(self.operations), stop_event=stop)
                self.start()
                locks = []

                def cancel(stopped):
                    if stopped is not None:
                        locks.append(stopped)
                        if len(locks) == (1 if action == 'stage' else 2):
                            self.check.side_effect = AssertionError('No journal poll at publication')
                            stop.set()
                    _local_stop(stopped)

                with patch.object(git_repository, '_local_stop', cancel), self.assertRaisesRegex(ProjectError, 'stopped'):
                    self.delivery.publish(_ANSWER)
                self.assertTrue(locks[-1].is_set())
                self.assertEqual(self.git('show', ':app.py'), 'print(1)' if action == 'stage' else 'print(2)')
                self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
                self.assertNotIn('git_push', self.names())
                self.check.side_effect = None
                self.git('restore', '--source=HEAD', '--staged', '--worktree', '--', 'app.py')
                self.git('switch', 'main')

    def test_stop_during_push_review_is_not_consent(self):
        self.start()

        def stop(kind, summary, detail):
            if summary == 'git_push':
                self.check.side_effect = ProjectError('Stopped.')
            return True

        self.approve.side_effect = stop
        with self.assertRaisesRegex(ProjectError, 'Stopped'):
            self.delivery.publish(_ANSWER)
        self.assertNotEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertEqual(self.names(), ['git_create_branch'])

    def test_drift_of_account_origin_or_metadata_directory_during_review(self):
        for change in ('login', 'origin', 'metadata'):
            with self.subTest(change=change):
                self.delivery = self.new(index=1 + len(self.operations))
                self.start()

                def replace(*_):
                    if change == 'login':
                        self.gh.accounts.return_value = 'other', ['other'], {'other'}
                    elif change == 'origin':
                        self.git('remote', 'set-url', 'origin', 'https://github.com/other/sample.git')
                    else:
                        saved = self.home / 'previous'
                        (self.root / '.git').rename(saved)
                        shutil.copytree(saved, self.root / '.git')
                    return True

                self.approve.side_effect = replace
                with self.assertRaises(ProjectError):
                    self.delivery.publish(_ANSWER)
                self.assertFalse(self.git('diff', '--cached'))
                self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
                self.approve.side_effect = None
                self.gh.accounts.return_value = 'fixture', ['fixture'], {'fixture'}
                self.git('remote', 'set-url', 'origin', 'https://github.com/fixture-org/sample.git')
                self.file.write_bytes(b'print(1)\n')
                self.git('switch', 'main')

    def test_no_pr_disclosure_after_decline_and_no_fallback(self):
        self.start()
        self.approve.side_effect = lambda kind, summary, detail: summary != 'github_create_pr'
        for _ in range(2):
            with self.assertRaises(ProjectError):
                self.delivery.publish(_ANSWER)
        self.assertEqual(self.names(), ['git_create_branch', 'git_push'])
        self.assertEqual(self.delivery.url, '')

    def test_uncertain_create_never_returns_untrusted_url_or_retries(self):
        self.start()
        self.responses['github_create_pr'] = {'url': _URL + '?private'}
        for _ in range(2):
            with self.assertRaises(ProjectError) as error:
                self.delivery.publish(_ANSWER)
            self.assertNotIn('private', str(error.exception))
        self.assertEqual(self.names().count('github_create_pr'), 1)
        self.assertEqual(self.delivery.url, '')

    def test_unready_pr_cannot_be_turned_into_approval_by_the_caller(self):
        self.publish()
        self.ready = False
        result = self.delivery.inspect()
        result['ready'] = True
        with self.assertRaises(ProjectError):
            self.delivery.finish(result)
        self.assertNotIn('github_merge_pr', self.names())

    def test_inspection_preserves_checked_review_feedback_without_aliasing(self):
        self.publish()
        self.ready = False
        feedback = [dict(path='app.py', body='Check the empty case.')]
        self.responses['github_review_pr'] = dict(unresolved=1, feedback=feedback, feedbackWithheld=True)
        result = self.delivery.inspect()
        self.assertEqual(result['unresolved'], 1)
        self.assertTrue(result['feedbackWithheld'])
        self.assertEqual(result['feedback'], feedback)
        result['feedback'][0]['path'] = 'different'
        self.assertEqual(feedback[0]['path'], 'app.py')
        self.assertTrue(any('Check the empty case.' in str(c) for c in self.share.call_args_list))

    def test_inspection_refuses_private_diff_before_returning_it(self):
        self.publish()
        self.responses['github_review_pr'] = {'diff': 'password=fixture'}
        with self.assertRaises(ProjectError) as error:
            self.delivery.inspect()
        self.assertNotIn('fixture', str(error.exception))
        self.assertNotIn('github_merge_pr', self.names())

    def test_check_share_filters_nested_feedback_before_inspection_returns(self):
        self.publish()
        self.responses['github_review_pr'] = dict(feedback=[dict(path='app.py', body='withheld fixture')])

        def privacy(value):
            if 'withheld fixture' in str(value):
                raise ProjectError('Withheld.')

        self.share.side_effect = privacy
        with self.assertRaisesRegex(ProjectError, 'Withheld'):
            self.delivery.inspect()
        self.assertNotIn('github_merge_pr', self.names())

    def test_inspection_cannot_release_a_different_patch_from_the_native_preview(self):
        self.publish()
        self.responses['github_review_pr'] = {'diff': 'different review data'}
        with self.assertRaises(ProjectError):
            self.delivery.inspect()
        self.assertNotIn('github_merge_pr', self.names())

    def test_recheck_cannot_transfer_the_review_to_new_github_nodes(self):
        self.publish()
        self.ready = False
        inspected = self.delivery.inspect()
        self.assertNotIn('PR_1', str(inspected))
        self.assertNotIn('PR_1', str(self.share.call_args_list))
        self.ready = True
        self.pull_identity = ('R_2', 'PR_2')
        with self.assertRaises(ProjectError):
            self.delivery.inspect()
        self.assertNotIn('github_merge_pr', self.names())

    def test_changed_pr_base_invalidates_previous_review(self):
        self.publish()
        old = self.delivery.inspect()
        self.responses['github_review_pr'] = {'baseHead': 'b' * 40}
        with self.assertRaises(ProjectError):
            self.delivery.inspect()
        with self.assertRaises(ProjectError):
            self.delivery.finish(old)
        self.assertNotIn('github_merge_pr', self.names())

    def test_approved_review_does_not_transfer_to_another_commit(self):
        self.publish()
        old = self.delivery.inspect()
        self.file.write_bytes(b'print(3)\n')
        self.delivery.revise('Updated the empty case.')
        self.delivery.inspect()
        with self.assertRaises(ProjectError):
            self.delivery.finish(old)
        self.assertNotIn('github_merge_pr', self.names())

    def test_revision_limit_blocks_another_round_after_inspection(self):
        self.publish()
        self.delivery.inspect()
        self.file.write_bytes(b'print(3)\n')
        self.delivery.revise('Updated.')
        self.delivery.inspect()
        self.file.write_bytes(b'print(4)\n')
        with self.assertRaises(ProjectError):
            self.delivery.revise('Again.')
        self.assertEqual(self.names().count('git_push'), 2)
        self.assertFalse(self.git('diff', '--cached'))

    def test_sibling_claiming_main_prevents_merge_before_publication(self):
        self.publish()
        review = self.delivery.inspect()
        self.git('worktree', 'add', str(self.home / 'other'), 'main')
        with self.assertRaisesRegex(ProjectError, 'another worktree'):
            self.delivery.finish(review)
        self.assertNotIn('github_merge_pr', self.names())
        self.assertEqual(self.git('branch', '--show-current'), self.branch)

    def test_moved_main_refuses_fast_forward_even_after_verified_merge(self):
        self.publish()
        review = self.delivery.inspect()
        self.tip.side_effect = lambda _: 'c' * 40
        with self.assertRaises(ProjectError):
            self.delivery.finish(review)
        self.assertNotIn('git_pull', self.names())
        self.assertEqual(self.git('rev-parse', 'main'), self.base)
        self.assertEqual(self.delivery.url, _URL)

    def test_tip_changes_between_pull_confirmation_and_fetch_never_update_local_main(self):
        stop = _WorkerStop(self.check)
        self.delivery = self.new(stop_event=stop)
        self.publish()
        review = self.delivery.inspect()
        perform = self.workflow

        def move_after_consent(project, name, args, confirm, stopped, share, **options):
            if name != 'git_pull':
                return perform(project, name, args, confirm, stopped, share, **options)
            self.assertTrue(confirm(name, 'Fixture pull'))
            tree = self.git('rev-parse', self.remote + '^{tree}')
            newer = self.git('commit-tree', tree, '-p', self.remote, '-m', 'Later change')
            self.git('update-ref', 'refs/remotes/origin/main', newer)
            self.assertFalse(stop.is_set_now())  # Scoped preflight must not change the shared callback.
            stopped.is_set_now()  # The native transport polls again after fetch.
            self.git('merge', '--ff-only', newer)
            return dict(branch='main', head=newer, message='Changed')

        with patch.object(devtonic_suite.git_workflow, 'perform', move_after_consent), self.assertRaises(ProjectError):
            self.delivery.finish(review)
        self.assertEqual(self.names()[-1], 'git_switch_branch')
        self.assertEqual(self.git('rev-parse', 'main'), self.base)

    def test_denying_merge_preserves_the_open_pr_and_feature_checkout(self):
        self.publish()
        reviewed = self.delivery.inspect()
        self.approve.return_value = False
        with self.assertRaises(ProjectError):
            self.delivery.finish(reviewed)
        self.assertEqual(self.delivery.url, _URL)
        self.assertEqual(self.names()[-1], 'github_review_pr')
        self.assertEqual(self.git('branch', '--show-current'), self.branch)
        self.assertEqual(self.git('rev-parse', 'main'), self.base)

    def test_refused_switch_after_merge_reports_the_verified_squash_without_stage_credit(self):
        self.publish()
        reviewed = self.delivery.inspect()
        self.approve.side_effect = lambda _, summary, detail: summary != 'git_switch_branch'
        with self.assertRaises(ProjectError) as failure:
            self.delivery.finish(reviewed)
        self.assertIn(self.remote, str(failure.exception))
        self.assertIn('declined', str(failure.exception))
        self.assertEqual(self.names()[-1], 'github_merge_pr')
        self.assertEqual(self.git('branch', '--show-current'), self.branch)
        self.assertEqual(self.git('rev-parse', 'main'), self.base)

    def test_merge_never_runs_with_a_modified_patch(self):
        self.publish()
        review = self.delivery.inspect()
        review['diff'] += 'unreviewed'
        with self.assertRaises(ProjectError):
            self.delivery.finish(review)
        self.assertNotIn('github_merge_pr', self.names())

    def test_revise_requires_a_prior_inspection(self):
        self.publish()
        self.file.write_bytes(b'print(3)\n')
        self.approve.reset_mock()
        with self.assertRaises(ProjectError):
            self.delivery.revise('Checked.')
        self.approve.assert_not_called()
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.pushed)


class NativeWorkflowTests(Checkout):
    def test_new_work_during_origin_check_never_becomes_part_of_a_managed_stage(self):
        def late_edit(remote, branch, *, creating):
            self.assertTrue(creating)
            self.file.write_bytes(b'unrelated edit\n')
            return self.base

        with patch.object(git_sync._Remote, 'check_origin'), patch('devtonic_suite.git_workflow._live_main', late_edit):
            with self.assertRaisesRegex(ProjectError, 'clean'):
                self.delivery.begin()
        self.assertEqual(self.file.read_bytes(), b'unrelated edit\n')
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        self.assertEqual(self.git('branch', '--format=%(refname:short)'), 'main')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)

    def test_file_only_origin_and_native_workflow_on_both_feature_heads(self):
        # Exercise the actual branch, push, pull and working-tree transactions.
        # Only the origin's GitHub display identity and the PR service are doubles.
        (self.home / '.gitconfig').write_bytes(b'[core]\n\tautocrlf = true\n')
        image = self.tracked_binary()
        origin = self.home / 'bare.git'
        self.enterContext(patch.dict(os.environ, GIT_ALLOW_PROTOCOL='file'))
        self.git('init', '--bare', '--template=', '--initial-branch=main', str(origin))
        self.git('remote', 'set-url', 'origin', str(origin))
        self.git('push', '-u', 'origin', 'main')

        def identity(url):
            self.assertEqual(url, str(origin))
            return url, 'Local fixture', 'fixture-org/sample'

        def remote(branch):
            return self.git('--git-dir', str(origin), 'rev-parse', 'refs/heads/' + branch)

        def connection(*nodes):
            return dict(totalCount=len(nodes), nodes=list(nodes), pageInfo=dict(hasNextPage=False))

        row = dict(id='PR', number=5, author={'login': 'fixture'}, isCrossRepository=False, state='OPEN',
                   baseRepository={'id': 'R'}, headRepository={'id': 'R'}, baseRefOid=self.base,
                   mergeStateStatus='CLEAN', autoMergeRequest=None, reviewDecision='APPROVED',
                   reviewThreads=connection())

        def mutate(query, variables):
            data = variables['input']
            if query == git_github._CREATE:
                self.assertFalse(data['draft'])
                self.assertIn(data['body'], self.approve.call_args.args[2])
                row.update(title=data['title'], body=data['body'])
                return {'createPullRequest': {'pullRequest': row}}
            self.assertEqual(query, git_github._MERGE)
            self.assertEqual(data, dict(pullRequestId='PR', mergeMethod='SQUASH', expectedHeadOid=remote(branch)))
            # A GitHub merge only changes the server. A push from the working
            # copy can also advance origin/main even with a URL on Git 2.56+.
            bare = ('--git-dir', str(origin))
            tree = self.git(*bare, 'rev-parse', remote(branch) + '^{tree}')
            self.remote = self.git(*bare, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                                   'commit-tree', tree, '-p', self.base, '-m', 'Squash')
            self.git(*bare, 'update-ref', 'refs/heads/main', self.remote, self.base)
            self.assertEqual(self.git('rev-parse', 'refs/remotes/origin/main'), self.base)
            row.update(merged=True, state='MERGED', mergeCommit=dict(oid=self.remote, tree=dict(oid=tree),
                       parents=connection(dict(oid=self.base))))
            return {'mergePullRequest': {'pullRequest': row}}

        def view(target, login, number, fields):
            self.assertEqual((target, login, number), ('fixture-org/sample', 'fixture', 5))
            head = remote(branch)
            checks = connection(dict(__typename='StatusContext', state='SUCCESS'))
            commit = dict(oid=head, statusCheckRollup=dict(state='SUCCESS', contexts=checks))
            rule = dict(requiresApprovingReviews=True, requiredApprovingReviewCount=1)
            row.update(headRef=dict(name=branch, target=dict(oid=head)), commits=dict(nodes=[dict(commit=commit)]),
                       baseRef=dict(name='main', target=dict(oid=remote('main')), branchProtectionRule=rule),
                       latestOpinionatedReviews=connection(dict(state='APPROVED', commit=dict(oid=head))))
            pull = dict(head=branch, oid=head, number=number, base='main', url=_URL, title=row['title'],
                        mergeable='MERGEABLE', draft=False)
            return 'R', row, pull

        self.gh.graphql.side_effect = mutate
        self.gh.view.side_effect = view
        with patch.object(git_repository, '_origin', side_effect=identity):
            self.delivery.begin()
            branch = self.git('branch', '--show-current')
            self.gh.repository.side_effect = lambda *_a, **_kw: dict(id='R', base=dict(name='main'),
                head=dict(name=branch, target=dict(oid=remote(branch))))
            self.file.write_bytes(b'print(2)\n')
            self.delivery.publish('Implemented.')
            old = self.delivery.inspect()
            self.assertNotIn(image.name, old['diff'])
            self.assertIn(old['diff'], self.approve.call_args.args[2])
            self.file.write_bytes(b'print(3)\n')
            self.delivery.revise('Corrected.')
            new = self.delivery.inspect()
            self.assertEqual(new['branch'], old['branch'])
            self.assertNotEqual(new['head'], old['head'])
            self.assertTrue(new['reviews']['passed'])
            self.assertEqual(new['checks']['passed'], 1)
            self.assertEqual(self.delivery.finish(new), self.remote)
        self.assertEqual(self.gh.graphql.call_count, 2)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.git('--git-dir', str(origin), 'rev-parse', 'main'))
        self.assertEqual(self.git('branch', '--show-current'), 'main')
        self.assertFalse(self.git('status', '--porcelain'))
        self.assertEqual(self.file.read_bytes(), b'print(3)\n')
        self.assertEqual(image.read_bytes(), b'\0image')
