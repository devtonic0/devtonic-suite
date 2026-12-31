"""GitHub clicks against a disposable CLI double. Never run an installed gh."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import Project, ProjectError


_REPO = 'fixture-org/sample'
_OID = '1a' * 20
_PR = dict(id='PR_5', number=5, title='Ship a change', state='OPEN', headRefName='feat/thing',
           baseRefName='main', headRefOid=_OID, isDraft=False, mergeable='MERGEABLE',
           url=f'https://github.com/{_REPO}/pull/5')
_ACCOUNTS = [dict(login='fixture', active=True, state='success'),
             dict(login='alternate', active=False, state='success')]
_CREATE = dict(title=_PR['title'], body='## Details\n\n- Test ✓\n', draft=False, login='fixture', base='main')
_MERGE = dict(number=5, oid=_OID, base='main', login='fixture')
_READY = dict(_PR, mergeStateStatus='CLEAN', reviewDecision='APPROVED', autoMergeRequest=None)
_CREATED = dict(_PR, body=_CREATE['body'], author={'login': 'fixture'}, isCrossRepository=False)
_MERGED = dict(_PR, state='MERGED', merged=True, mergeCommit={'oid': 'b' * 40})
_POPEN = subprocess.Popen
# This process only exchanges synthetic fixture bytes in a private temp directory.
_CHILD = '''
from pathlib import Path
import sys, time
path = Path(sys.argv[1])
path.with_suffix('.input').write_bytes(sys.stdin.buffer.read())
sys.stderr.buffer.write(b'private diagnostic\\n')
stream = sys.stderr if sys.argv[2] == 'login' else sys.stdout
stream.buffer.write(path.read_bytes())
stream.flush()
if sys.argv[3] == 'hang':
    time.sleep(30)
sys.exit(int(sys.argv[3]))
'''


def _data(viewer='fixture', **fields):
    return {'data': {'viewer': {'login': viewer},
                     'repository': {'id': 'R_1', 'nameWithOwner': _REPO, **fields}}}


def _published(**changes):
    refs = dict(head={'name': 'feat/thing', 'target': {'oid': _OID}}, base={'name': 'main'})
    return _data(**{**refs, **changes})


def _receipt(action, row):
    return {'data': {action: {'pullRequest': row}}}


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, dict(HOME=str(self.home), USERPROFILE=str(self.home),
                                                       HERMES_HOME=str(self.home / 'profile'),
                                                       GH_TOKEN='ambient', GH_CONFIG_DIR='untrusted',
                                                       GITHUB_TOKEN='ambient', GIT_DIR='untrusted',
                                                       GH_HOST='other.invalid', GH_DEBUG='api')))
        root = self.home / 'work'
        root.mkdir()
        self.repo = SimpleNamespace(project=Project(root), head=_OID, branch='feat/thing',
                                    info=dict(github=_REPO, base='main', upstream='origin/feat/thing'))
        self.exe = self.home / '.local/bin' / ('gh.exe' if os.name == 'nt' else 'gh')
        self.exe.parent.mkdir(parents=True)
        self.exe.touch(mode=0o700)
        self.check = Mock(return_value=None)
        self.confirm = Mock(return_value=True)
        self.device = Mock(return_value=True)
        self.replies = []
        self.calls = []
        self.enterContext(patch.object(subprocess, 'Popen', side_effect=self.launch))
        from devtonic_suite import git_github
        self.github = git_github

    def launch(self, command, **options):
        self.assertEqual(Path(command[0]), self.exe)
        args = command[1:]
        self.assertFalse(options.get('shell'))
        cwd = Path(options['cwd']).resolve()
        self.assertFalse(cwd.is_relative_to(self.repo.project.root))
        self.assertFalse((cwd / '.git').exists())
        env = options['env']
        self.assertEqual(env['GH_PROMPT_DISABLED'], '1')
        self.assertEqual(env['GH_BROWSER'], os.devnull)
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['GH_NO_UPDATE_NOTIFIER'], '1')
        self.assertEqual(env['GIT_CEILING_DIRECTORIES'], str(cwd.parent))
        self.assertEqual(Path(env['GIT_CONFIG_GLOBAL']).parent, cwd)
        self.assertEqual(options['stdin'], subprocess.PIPE if '--input' in args else subprocess.DEVNULL)
        self.assertEqual(env['HOME'], str(self.home))
        self.assertFalse({'GH_TOKEN', 'GITHUB_TOKEN', 'GH_DEBUG', 'GIT_DIR', 'GH_CONFIG_DIR'} & env.keys())
        self.assertNotIn('untrusted', env.values())
        self.assertNotIn('other.invalid', env.values())
        self.assertIn('--hostname', args)
        self.assertEqual(args[args.index('--hostname') + 1], 'github.com')
        self.assertTrue(self.replies, f'Unexpected gh {args[:2]}')
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply()
        data, code = reply if isinstance(reply, tuple) else (reply, 0)
        path = self.home / f'call{len(self.calls)}'
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.calls.append((args, path))
        mode = 'login' if args[:2] == ['auth', 'login'] else 'regular'
        return _POPEN([sys.executable, '-I', '-B', '-c', _CHILD, str(path), mode, str(code)], **options)

    def perform(self, action, **args):
        return self.github.perform(self.repo, action, args, self.confirm, self.check, self.device)

    def request(self, index):
        args, path = self.calls[index]
        self.assertEqual(args[:2], ['api', 'graphql'])
        self.assertEqual(args[args.index('--input') + 1], '-')
        return json.loads(path.with_suffix('.input').read_bytes())

    def test_clicked_status_exposes_only_accounts_and_bounded_public_pr_fields(self):
        self.replies = [[*_ACCOUNTS, dict(login='broken', active=False, state='error', error='private')],
                        _data(pullRequests={'nodes': [dict(_PR, body='private', other='untrusted')]})]
        result = self.perform('github')
        self.assertEqual(result, dict(available=True, login='fixture', accounts=['fixture', 'alternate'],
                                      pulls=[dict(number=5, title=_PR['title'], head='feat/thing', base='main',
                                                  oid=_OID, draft=False, mergeable='MERGEABLE', url=_PR['url'])],
                                      message=''))
        auth = self.calls[0][0]
        self.assertEqual(auth[:2], ['auth', 'status'])
        self.assertEqual(auth[auth.index('--json') + 1], 'hosts')
        self.assertIn('--no-refresh', auth)
        self.assertIn('--jq', auth)
        self.assertNotIn('--show-token', auth)
        query = self.request(1)
        self.assertEqual(query['variables'], {'owner': 'fixture-org', 'name': 'sample'})
        self.assertIn('OPEN', query['query'])
        self.assertRegex(query['query'], r'first:\s*10\b')
        self.confirm.assert_not_called()
        self.device.assert_not_called()

    def test_no_cli_no_account_or_no_github_origin_never_query_prs(self):
        with patch.object(self.github, '_executable', return_value=None):
            result = self.perform('github')
            self.assertFalse(result['available'])
            self.assertTrue(result['message'])
            with self.assertRaises(ProjectError):
                self.perform('login')
        self.replies = [[], _ACCOUNTS]
        result = self.perform('github')
        self.assertEqual((result['login'], result['accounts'], result['pulls']), ('', [], []))
        self.repo.info['github'] = ''
        result = self.perform('github')
        self.assertEqual((result['login'], result['pulls']), ('fixture', []))
        self.assertTrue(result['message'])
        self.assertEqual([cmd[:2] for cmd, _ in self.calls], [['auth', 'status']] * 2)

    def test_suspicious_links_private_text_and_malformed_pr_data_stay_off_the_bridge(self):
        invalid = [dict(url='https://github.com@other.invalid/r/5'), dict(url=_PR['url'] + '?x=private'),
                   dict(url=_PR['url'] + '0'), dict(headRefOid='1a'), dict(number=True), dict(isDraft='false'),
                   dict(baseRefName='..'), dict(headRefName='test\nprivate'), dict(title='password=private'),
                   dict(mergeable='private')]
        self.replies = [_ACCOUNTS, _data(pullRequests={'nodes': [dict(_PR, **bad) for bad in invalid]})]
        result = self.perform('github')
        self.assertFalse(result['pulls'])
        self.assertTrue(result['message'])
        self.assertNotIn('private', json.dumps(result))

    def test_failed_listing_does_not_disclose_cli_output_or_lose_accounts(self):
        for bad in [(b'private output', 1), b'not json: private', _data(viewer='switched'),
                    {'errors': [{'message': 'private'}]}]:
            with self.subTest(bad=bad):
                self.replies = [_ACCOUNTS, bad]
                result = self.perform('github')
                self.assertEqual(result['accounts'], ['fixture', 'alternate'])
                self.assertEqual(result['pulls'], [])
                self.assertTrue(result['message'])
                self.assertNotIn('private', json.dumps(result))

    def test_switch_and_logout_require_exact_account_and_verified_readback(self):
        switched = [dict(a, active=not a['active']) for a in _ACCOUNTS]
        for action, command, after in [('switchAccount', 'switch', switched),
                                       ('logout', 'logout', _ACCOUNTS[:1])]:
            with self.subTest(action=action):
                self.calls.clear()
                self.replies = [_ACCOUNTS, _ACCOUNTS, b'private detail', after]
                result = self.perform(action, login='alternate')
                self.assertEqual(set(result), {'message'})
                self.assertNotIn('private', result['message'])
                self.assertIn('alternate', self.confirm.call_args.args[0])
                self.assertEqual([a[1] for a, _ in self.calls], ['status', 'status', command, 'status'])
                args = self.calls[2][0]
                self.assertEqual(args[args.index('--user') + 1], 'alternate')
                self.replies = [_ACCOUNTS, _ACCOUNTS, b'private detail', _ACCOUNTS]
                with self.assertRaises(ProjectError):
                    self.perform(action, login='alternate')
        self.replies = [_ACCOUNTS, _ACCOUNTS, b'', [*_ACCOUNTS[:1], dict(_ACCOUNTS[1], state='error')]]
        with self.assertRaises(ProjectError):
            self.perform('logout', login='alternate')  # broken authentication is not removal
        self.replies = [_ACCOUNTS]
        with self.assertRaises(ProjectError):
            self.perform('logout', login='unlisted')

    def test_sign_out_cannot_claim_success_if_an_unrelated_account_disappeared(self):
        self.replies = [_ACCOUNTS, _ACCOUNTS, b'', []]
        with self.assertRaises(ProjectError):
            self.perform('logout', login='fixture')
        self.replies = [_ACCOUNTS[:1], _ACCOUNTS[:1], b'', []]
        self.assertTrue(self.perform('logout', login='fixture')['message'])

    def test_private_device_errors_and_failed_auth_are_never_replayed_or_returned(self):
        code = b'! First copy your one-time code: ABCD-1234\n'
        for failure in [RuntimeError('private diagnostic'), None]:
            self.replies = [[], [], (code, 1)]
            self.device.side_effect = failure
            with self.assertRaises(ProjectError) as error:
                self.perform('login')
            self.assertNotIn('private', str(error.exception))
            self.assertNotIn('ABCD-1234', str(error.exception))
        self.assertEqual([args[1] for args, _ in self.calls].count('login'), 2)

    def test_replaced_executable_or_runtime_error_cannot_start_a_mutation(self):
        self.confirm.side_effect = lambda _: self.exe.write_bytes(b'updated') and True
        with self.assertRaises(ProjectError):
            self.perform('mergePr', **_MERGE)
        self.assertFalse(self.calls)
        with patch.object(self.github, '_executable', side_effect=RuntimeError('private failure')):
            with self.assertRaises(ProjectError) as failure:
                self.perform('mergePr', **_MERGE)
            self.assertNotIn('private', str(failure.exception))

    def test_account_changes_refuse_decline_bogus_acceptance_and_stale_state(self):
        for action, args in [('login', {}), ('switchAccount', dict(login='alternate')),
                             ('logout', dict(login='fixture'))]:
            with self.subTest(action=action):
                self.confirm.return_value = 1
                self.replies = [_ACCOUNTS]
                self.assertIs(self.perform(action, **args), False)
                self.confirm.return_value = True
                self.replies = [_ACCOUNTS, _ACCOUNTS[:1]]
                with self.assertRaises(ProjectError):
                    self.perform(action, **args)
                self.replies = [_ACCOUNTS]
                self.confirm.side_effect = lambda _: setattr(self.repo, 'branch', 'changed') or True
                with self.assertRaises(ProjectError):
                    self.perform(action, **args)
                self.confirm.side_effect = None
                self.repo.branch = 'feat/thing'
        self.assertTrue(all(a[:2] == ['auth', 'status'] for a, _ in self.calls))
        self.device.assert_not_called()

    def test_login_one_time_code_reaches_only_the_native_callback(self):
        output = (b'! First copy your one-time code: ABCD-1234\n'
                  b'Open https://github.com/login/device\nprivate diagnostic\n')
        self.replies = [[], [], output, _ACCOUNTS]
        result = self.perform('login')
        self.device.assert_called_once_with('ABCD-1234')
        self.assertIn('fixture', result['message'])
        self.assertEqual(set(result), {'message'})
        self.assertNotIn('ABCD-1234', repr((self.confirm.call_args, result, self.calls)))
        self.assertNotIn('private', result['message'])
        auth = self.calls[2][0]
        self.assertEqual(auth[:2], ['auth', 'login'])
        self.assertIn('--web', auth)
        self.assertEqual(auth[auth.index('--git-protocol') + 1], 'https')
        self.assertNotIn('--with-token', auth)
        self.assertNotIn('--clipboard', auth)
        self.assertNotIn('--insecure-storage', auth)
        self.replies = [[], [], output, []]
        with self.assertRaises(ProjectError):
            self.perform('login')

    def test_login_decline_stops_polling_bad_codes_output_limit_and_timeout_fail_closed(self):
        self.device.return_value = False
        self.replies = [[], [], (b'First copy your one-time code: ABCD-1234\n', 'hang')]
        self.assertIs(self.perform('login'), False)
        self.device.assert_called_once_with('ABCD-1234')
        self.device.reset_mock()
        for output in (b'ABCD-1234\n', b'one-time code: BAD-CODE\n',
                       (b'private output\n', 1), b'x' * (self.github._LIMIT + 1), (b'', 'hang')):
            self.replies = [[], [], output]
            with patch.object(self.github, '_LOGIN_TIMEOUT', 0.3), self.assertRaises(ProjectError) as error:
                self.perform('login')
            self.assertNotIn('private', str(error.exception))
            self.assertNotIn('ABCD-1234', str(error.exception))
        self.device.assert_not_called()

    def test_malformed_credentials_and_extra_fields_never_reach_gh(self):
        for action, args in [('logout', {'login': '--help'}), ('login', {'token': 'private'}),
                             ('github', {'hostname': 'other.invalid'}), ('switchAccount', {'login': 'a\nb'}),
                             ('logout', {'login': 'fixture', 'extra': True}), ('run', {'cmd': 'auth'})]:
            with self.subTest(action=action), self.assertRaises(ProjectError):
                self.perform(action, **args)
        self.assertFalse(self.calls)
        self.confirm.assert_not_called()

    def test_create_and_draft_publish_exact_reviewed_text_from_the_verified_branch(self):
        for draft in (False, True):
            with self.subTest(draft=draft):
                self.calls.clear()
                created = dict(_CREATED, isDraft=draft, body=_CREATE['body'].replace('\n', '\r\n'))
                self.replies = [_ACCOUNTS, _published(), _receipt('createPullRequest', created),
                                _data(pullRequest=created)]
                result = self.perform('createPr', **dict(_CREATE, draft=draft))
                self.assertEqual(result['url'], _PR['url'])
                self.assertTrue(result['message'])
                review = self.confirm.call_args.args[0]
                for field in (_REPO, _OID, 'feat/thing', 'main', 'fixture', _CREATE['title'], _CREATE['body']):
                    self.assertIn(field, review)
                self.assertEqual('draft' in review.partition('\n\n')[0].lower(), draft)
                self.assertEqual(len(self.calls), 4)
                self.assertNotIn(_CREATE['title'], repr(self.calls))
                preflight = self.request(1)
                self.assertIn('refs/heads/feat/thing', preflight['variables'].values())
                self.assertIn('refs/heads/main', preflight['variables'].values())
                create = self.request(2)
                self.assertIn('createPullRequest', create['query'])
                self.assertEqual(create['variables']['input'], dict(repositoryId='R_1', headRefName='feat/thing',
                                 baseRefName='main', title=_CREATE['title'], body=_CREATE['body'], draft=draft))
                self.assertEqual(self.request(3)['variables']['number'], 5)

    def test_merge_uses_reviewed_remote_pr_id_and_expected_head_not_local_head(self):
        self.repo.branch = 'other'
        self.repo.head = 'f' * 40
        self.replies = [_ACCOUNTS, _data(pullRequest=_READY), _receipt('mergePullRequest', _MERGED),
                        _data(pullRequest=_MERGED)]
        result = self.perform('mergePr', **_MERGE)
        self.assertEqual(result['url'], _PR['url'])
        self.assertTrue(result['message'])
        review = self.confirm.call_args.args[0]
        for field in ('squash', '#5', _REPO, _OID, 'main', 'fixture'):
            self.assertIn(field, review.lower())
        self.assertEqual(len(self.calls), 4)
        for i in (1, 3):
            self.assertEqual(self.request(i)['variables']['number'], 5)
        merge = self.request(2)
        self.assertIn('mergePullRequest', merge['query'])
        self.assertEqual(merge['variables']['input'], dict(pullRequestId='PR_5', expectedHeadOid=_OID,
                                                           mergeMethod='SQUASH'))
        self.assertNotRegex(merge['query'].lower(), r'admin|automerge|delete')

    def test_unpublished_stale_or_retargeted_branch_stops_before_create(self):
        for bad in [_published(head=None), _published(base=None), _published(viewer='another'),
                    _published(nameWithOwner='elsewhere/sample'), _published(base={'name': 'next'}),
                    _published(head={'name': 'other', 'target': {'oid': _OID}}),
                    _published(head={'name': 'feat/thing', 'target': {'oid': '2' * 40}})]:
            with self.subTest(bad=bad):
                self.calls.clear()
                self.replies = [_ACCOUNTS, bad]
                with self.assertRaises(ProjectError):
                    self.perform('createPr', **_CREATE)
                self.assertEqual(len(self.calls), 2)
                self.assertNotIn('mutation', self.request(1)['query'])

    def test_stale_draft_conflicting_blocked_and_auto_merge_prs_fail_before_mutation(self):
        for field, value in [('number', 6), ('headRefOid', 'f' * 40), ('baseRefName', 'next'),
                             ('url', 'https://github.com/other/sample/pull/5'), ('isDraft', True),
                             ('state', 'CLOSED'), ('mergeable', 'CONFLICTING'), ('mergeable', 'UNKNOWN'),
                             ('mergeStateStatus', 'BLOCKED'), ('reviewDecision', 'CHANGES_REQUESTED'),
                             ('autoMergeRequest', {'enabledAt': 'before'})]:
            with self.subTest(field=field, value=value):
                self.calls.clear()
                self.replies = [_ACCOUNTS, _data(pullRequest={**_READY, field: value})]
                with self.assertRaises(ProjectError):
                    self.perform('mergePr', **_MERGE)
                self.assertEqual(len(self.calls), 2)
                self.assertNotIn('mutation', self.request(1)['query'])

    def test_mutation_receipt_is_not_success_without_exact_followup_read(self):
        for action, args, before, operation, row, failures in [
                ('createPr', _CREATE, _published(), 'createPullRequest', _CREATED,
                 [dict(isDraft=True), dict(title='other'), dict(body='private'), dict(isCrossRepository=True),
                  dict(author={'login': 'another'}), dict(state='CLOSED'), dict(headRefName='other')]),
                ('mergePr', _MERGE, _data(pullRequest=_READY), 'mergePullRequest', _MERGED,
                 [dict(state='OPEN'), dict(merged=False), dict(mergeCommit=None), dict(mergeCommit={'oid': _OID})])]:
            for bad in [*failures, dict(baseRefName='other'), dict(headRefOid='f' * 40), dict(number=6),
                        dict(url=_PR['url'] + '?private'), dict(id='other')]:
                with self.subTest(operation=operation, bad=bad):
                    self.calls.clear()
                    self.replies = [_ACCOUNTS, before, _receipt(operation, row), _data(pullRequest={**row, **bad})]
                    with self.assertRaises(ProjectError) as error:
                        self.perform(action, **args)
                    self.assertNotIn('private', str(error.exception))
                    self.assertEqual(len(self.calls), 4)

    def test_review_precedes_network_and_rechecks_account_project_and_editor(self):
        for action, args in [('createPr', _CREATE), ('mergePr', _MERGE)]:
            with self.subTest(action=action):
                self.calls.clear()
                self.confirm.return_value = False
                self.assertIs(self.perform(action, **args), False)
                self.assertFalse(self.calls)
                self.confirm.return_value = True
                self.confirm.side_effect = lambda _: self.repo.info.update(github='other/repo') or True
                with self.assertRaises(ProjectError):
                    self.perform(action, **args)
                self.assertFalse(self.calls)
                self.repo.info['github'] = _REPO
                self.confirm.side_effect = None
                self.replies = [[dict(a, active=not a['active']) for a in _ACCOUNTS]]
                with self.assertRaises(ProjectError):
                    self.perform(action, **args)
                self.assertEqual(len(self.calls), 1)

                def edit_during_query():
                    self.check.side_effect = ProjectError('Editor changed.')
                    return _published() if action == 'createPr' else _data(pullRequest=_READY)

                self.replies = [_ACCOUNTS, edit_during_query]
                with self.assertRaisesRegex(ProjectError, 'Editor changed'):
                    self.perform(action, **args)
                self.check.side_effect = None
                self.assertEqual(len(self.calls), 3)

    def test_invalid_pr_fields_are_rejected_before_review(self):
        for action, args, invalid in [
                ('createPr', _CREATE, [dict(title=''), dict(title='a\nb'), dict(draft=1), dict(body='password=test'),
                                       dict(base='feat/thing'), dict(body='\0'), dict(body='x' * 65537)]),
                ('mergePr', _MERGE, [dict(number=True), dict(number=0), dict(oid='bad'), dict(oid='0' * 40),
                                     dict(admin=True)])]:
            for change in [*invalid, dict(base='--help'), dict(base='refs/heads/main'), dict(login='')]:
                with self.subTest(change=list(change)), self.assertRaises(ProjectError):
                    self.perform(action, **{**args, **change})
        self.assertFalse(self.calls)
        self.confirm.assert_not_called()

    def test_untrusted_remote_and_detached_branch_never_start_creation(self):
        for origin in ('', 'https://github.com/other/sample', 'other/..', 'other/sample#1', 'other/a/b'):
            self.repo.info['github'] = origin
            with self.assertRaises(ProjectError):
                self.perform('createPr', **_CREATE)
        self.repo.info['github'] = _REPO
        self.repo.branch = ''
        with self.assertRaises(ProjectError):
            self.perform('createPr', **_CREATE)
        self.assertFalse(self.calls)
        self.confirm.assert_not_called()

    def test_malformed_or_uncertain_write_receipts_never_succeed_or_retry(self):
        for failure in [(b'private error', 1), b'private malformed response', b'x' * (self.github._LIMIT + 1),
                        {'data': {}, 'errors': [{'message': 'private'}]},
                        _receipt('mergePullRequest', dict(_MERGED, merged=False)),
                        _receipt('mergePullRequest', dict(_MERGED, id='other'))]:
            self.calls.clear()
            self.replies = [_ACCOUNTS, _data(pullRequest=_READY), failure]
            with self.assertRaises(ProjectError) as error:
                self.perform('mergePr', **_MERGE)
            self.assertNotIn('private', str(error.exception))
            self.assertEqual(len(self.calls), 3)
