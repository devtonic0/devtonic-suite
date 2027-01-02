"""Foreground project tools. Disposable Git data, synthetic identity and no live GitHub."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import git_github, git_repository  # Keep the panel's _State class across sys.modules fixtures.
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.workspace import Workspace, open_session


TOOLS = {'git_status', 'git_init', 'git_stage', 'git_commit', 'github_status', 'github_publish_private'}
IGNORE = '.env\n.env.*\n!.env.example\nnode_modules/\nbuild/\n*.log\n'


class GitSetupTests(unittest.TestCase):
    def setUp(self):
        self.binary = shutil.which('git')
        if not self.binary:
            self.skipTest('Local Git required for repository fixture')
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                                     TMPDIR=str(self.home), HERMES_HOME=str(self.home / 'profile'),
                                     XDG_CONFIG_HOME=str(self.home / '.config'), DEVTONIC_SUITE_EXCLUDE='',
                                     DEVTONIC_SUITE_PROVIDER='local', DEVTONIC_SUITE_MODEL='demo'))
        # Git writes also check this profile's worker lease for the project.
        from devtonic_suite import home
        self.enterContext(patch.object(home, '_bound', None))
        os.environ['DEVTONIC_SUITE_PROFILE'] = 'default'
        home.initialize()
        (self.home / '.gitconfig').write_bytes(b'[user]\nname = Fixture\nemail = test@example.org\n')
        self.root = self.home / 'sample'
        self.root.mkdir()
        self.file = self.root / 'app.py'
        self.file.write_bytes(b'print(42)\n')
        self.project = Project(self.root)
        self.approve = Mock(return_value=True)
        self.session = Mock()
        self.enterContext(patch.dict(sys.modules, {
            'devtonic_suite.studio_agent': NS(StudioSession=Mock(return_value=self.session)),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text.replace('withheld fixture', '***'))}))
        self.enterContext(patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'))
        self.enterContext(patch('devtonic_suite.workspace.accounting'))
        self.enterContext(patch.object(git_github, '_executable', return_value=None))
        self.ws = Workspace()
        self.ws.options = {'instructions': ''}
        self.ws.project, self.ws.project_access, self.ws.approve = self.project, True, self.approve
        self.key = self.root, 'demo', 'local'
        self.ws._key = self.key
        self.session.ask.return_value = 'ok'
        self.ws._ask(self.key, 'fixture', None)
        self.assertEqual(self.ws.receive(), ('answer', 'ok'))
        self.calls = 0

    def git(self, *args):
        env = dict(HOME=str(self.home), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_ALLOW_PROTOCOL='', GIT_TERMINAL_PROMPT='0', PATH=os.defpath)
        if os.name == 'nt':
            env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
        return subprocess.check_output([self.binary, '-c', 'user.name=Fixture', '-c', 'user.email=test@example.org',
                                        *args], env=env, cwd=self.root, timeout=8, stderr=subprocess.PIPE)

    def call(self, tool, **args):
        self.calls += 1
        messages = []
        function = NS(name=tool, arguments=json.dumps(args))
        self.ws.plan.execute(NS(tool_calls=[NS(id=str(self.calls), function=function)]), messages, 'fixture')
        return json.loads(messages[0]['content'])

    def success(self, tool, **args):
        result = self.call(tool, **args)
        self.assertTrue(result.get('ok'), (tool, result))
        return result

    def initial(self):
        self.success('git_init')
        self.success('git_stage', paths=['app.py'])
        return self.success('git_commit', message='Initial import')['head']

    def test_desktop_agent_recovers_uncommitted_work_without_a_remote(self):
        head = self.initial()
        self.file.write_bytes(b'first revision\n')
        self.success('git_stage', paths=[self.file.name])
        self.file.write_bytes(b'latest revision\n')
        (self.root / 'extra.txt').write_bytes(b'new\n')
        before = self.success('git_status')
        self.approve.reset_mock()
        args = dict(head=head, branch='recovery/changes', localOnly=True)
        self.assertIn('error', self.call('git_switch_branch', **args))
        self.assertIn('error', self.call('git_create_branch', **(args | {'localOnly': 1})))
        result = self.success('git_create_branch', **args)
        self.approve.assert_called_once()
        self.assertEqual(self.approve.call_args.args[1], 'git_setup')
        self.assertEqual((result['branch'], result['head']), (args['branch'], head))
        after = self.success('git_status')
        self.assertEqual(after, before | {'branch': args['branch']})
        self.assertEqual(self.git('show', ':app.py'), b'first revision\n')
        self.assertEqual(self.file.read_bytes(), b'latest revision\n')
        self.assertNotIn('revision', repr(result))
        self.assertTrue(self.ws.plan.may_have_written)

    def test_local_setup_uses_exact_files_and_private_native_reviews(self):
        (self.root / '.env').write_bytes(b'never share\n')
        (self.root / 'other.txt').write_bytes(b'not selected\n')
        (self.root / 'build').mkdir()
        (self.root / 'build/out.txt').write_bytes(b'ignored\n')
        self.assertEqual(self.success('git_status')['state'], 'no-repo')
        self.success('write_file', path='.gitignore', content=IGNORE)
        self.assertEqual(self.success('read_file', path='.gitignore')['content'], IGNORE)
        self.success('edit_file', path='.gitignore', old_string='build/', new_string='dist/\nbuild/')
        self.success('git_init')
        self.assertEqual(self.git('symbolic-ref', 'HEAD'), b'refs/heads/main\n')
        self.assertEqual(self.git('ls-files'), b'')
        status = self.success('git_status')
        self.assertEqual({f['path'] for f in status['files']}, {'.gitignore', 'app.py', 'other.txt'})
        self.success('git_stage', paths=['.gitignore', 'app.py'])
        self.assertEqual(self.git('ls-files'), b'.gitignore\napp.py\n')
        result = self.success('git_commit', message='Initial import')
        self.assertEqual(result['head'], self.git('rev-parse', 'HEAD').strip().decode())
        self.assertEqual(self.git('show', 'HEAD:app.py'), self.file.read_bytes())
        self.assertEqual(self.git('show', 'HEAD:.gitignore'), (self.root / '.gitignore').read_bytes())
        self.assertEqual(self.git('status', '--porcelain'), b'?? other.txt\n')
        self.assertEqual(self.success('git_status')['head'], result['head'])
        reviews = [c.args[1:] for c in self.approve.call_args_list]
        self.assertEqual([kind for kind, _, _ in reviews], ['read'] + ['git_setup'] * 5)
        for _, summary, detail in reviews[-2:]:
            self.assertIn('app.py', detail)
            self.assertIn('.gitignore', detail)
            self.assertIn('print(42)', detail)
            self.assertNotIn('other.txt', detail)
        self.assertIn('Initial import', reviews[-1][2])
        self.assertTrue(self.ws.plan.may_have_written)
        self.assertNotIn('example.org', str(result))
        self.assertNotIn('app.py', str(self.ws.plan.activity))
        self.assertEqual((self.root / '.env').read_bytes(), b'never share\n')

    def test_ignore_exception_is_exact_and_does_not_expand_other_scopes(self):
        original = self.root / '.gitignore'
        original.write_bytes(IGNORE.encode())
        self.assertIn('error', self.call('write_file', path='.gitignore', content='*.py'))
        self.assertEqual(self.success('read_file', path='.gitignore')['content'], IGNORE)
        for path in ('.env', '.env.example', './.gitignore', './.git/config', '.git/config', '.GITIGNORE',
                     'other/.gitignore', '.gitignore/else', '../.gitignore'):
            self.assertIn('error', self.call('read_file', path=path))
            self.assertIn('error', self.call('write_file', path=path, content='no'))
        self.assertIn('error', self.call('write_file', path='.gitignore', content='password=fixture'))
        self.assertIn('error', self.call('write_file', path='.gitignore', content='x' * 300000))
        self.assertEqual(original.read_text(), IGNORE)
        for project in (self.project, self.project.for_tools(), self.project.for_tools('01-baseline')):
            with self.assertRaises(ProjectError):
                project.read('.gitignore')
        self.approve.side_effect = lambda *a: a[1] == 'read'
        self.assertIn('denied', self.call('write_file', path='.gitignore', content='different')['error'])
        self.assertEqual(original.read_text(), IGNORE)

    def test_git_panel_can_review_and_unstage_root_ignore_after_chat_commit_declined(self):
        self.success('write_file', path='.gitignore', content=IGNORE)
        self.success('git_init')
        self.success('git_stage', paths=['.gitignore', 'app.py'])
        self.approve.return_value = False
        self.assertIn('denied', self.call('git_commit', message='Initial import')['error'])
        self.assertEqual(self.git('ls-files'), b'.gitignore\napp.py\n')
        (self.root / '.other').write_text('hidden')
        (self.root / 'src').mkdir()
        (self.root / 'src/.gitignore').write_text('nested')

        host = Mock()
        host.confirm_git.return_value = True
        studio = Studio(git_host=host)
        self.addCleanup(studio.close)
        studio.choose(self.project)
        status = studio.handle(studio.epoch, 'git.status', {})
        self.assertCountEqual([(f['group'], f['path']) for f in status['files']],
                              [('staged', '.gitignore'), ('staged', 'app.py')])
        self.assertTrue(status['stagedSafe'])
        row = dict(snapshot=status['snapshot'], group='staged', path='.gitignore')
        self.assertIn('+node_modules/', studio.handle(studio.epoch, 'git.diff', row)['diff'])
        studio.handle(studio.epoch, 'git.action', dict(action='unstage', **row))
        host.confirm_git.assert_called_once()
        self.assertEqual(self.git('ls-files'), b'app.py\n')
        self.assertEqual((self.root / '.gitignore').read_text(), IGNORE)
        self.assertIn({'group': 'untracked', 'path': '.gitignore', 'status': '?'},
                      studio.handle(studio.epoch, 'git.status', {})['files'])
        with self.assertRaises(ProjectError):
            studio.handle(studio.epoch, 'files.open', {'path': '.gitignore'})
        listing = studio.handle(studio.epoch, 'files.list', {'path': ''})
        self.assertNotIn('.gitignore', {row['path'] for row in listing['entries']})

    def test_stage_refuses_hidden_ignored_unreviewable_or_changed_files_atomically(self):
        (self.root / '.gitignore').write_text('ignored\n')
        for path, text in (('.env', 'private'), ('ignored', 'ignored'), ('bad', 'withheld fixture'),
                           ('unsafe', 'password=fixture'), ('binary', '\0data')):
            (self.root / path).write_text(text)
        self.success('git_init')
        self.approve.reset_mock()
        for paths in ([], 'app.py', ['.'], ['*'], ['app.py', 'app.py'], ['app.py', '../other'], [True],
                      ['app.py', '.env'], ['app.py', 'ignored'], ['app.py', 'bad'], ['unsafe'], ['binary']):
            with self.subTest(paths=paths):
                self.assertIn('error', self.call('git_stage', paths=paths))
        self.approve.assert_not_called()
        self.approve.side_effect = lambda *a: self.file.write_bytes(b'new text\n') and True
        self.assertIn('error', self.call('git_stage', paths=['.gitignore', 'app.py']))
        self.assertEqual(self.git('ls-files'), b'')

    def test_commit_refuses_hidden_index_or_an_index_changed_in_review(self):
        self.success('git_init')
        self.success('git_stage', paths=['app.py'])
        (self.root / '.env').write_bytes(b'never publish')
        self.approve.reset_mock()
        self.approve.side_effect = lambda *a: not self.git('add', '.env')
        for _ in range(2):
            self.assertIn('error', self.call('git_commit', message='Initial import'))
        self.assertEqual(self.approve.call_count, 1)
        self.assertFalse((self.root / '.git/refs/heads/main').exists())
        self.assertEqual(self.git('ls-files'), b'.env\napp.py\n')

    def test_limited_worktree_does_not_block_a_fully_reviewed_index(self):
        for i in range(201):
            (self.root / f'other-{i}.txt').write_bytes(b'not selected\n')
        self.success('git_init')
        self.success('git_stage', paths=['app.py'])
        status = self.success('git_status')
        self.assertTrue(status['limited'])
        self.assertTrue(status['stagedSafe'])
        self.approve.reset_mock()
        head = self.success('git_commit', message='Selected file only')['head']
        self.approve.assert_called_once()
        detail = self.approve.call_args.args[-1]
        self.assertIn('print(42)', detail)
        self.assertNotIn('other-', detail)
        self.assertEqual(self.git('ls-tree', '-r', '--name-only', 'HEAD'), b'app.py\n')

        self.git('add', '--', 'other-*.txt')
        status = self.success('git_status')
        self.assertTrue(status['limited'])
        self.assertFalse(status['stagedSafe'])
        self.approve.reset_mock()
        self.assertIn('error', self.call('git_commit', message='Incomplete review'))
        self.approve.assert_not_called()
        self.assertEqual(self.git('rev-parse', 'HEAD').strip().decode(), head)

    def test_git_init_decline_and_stop_are_final_and_do_not_launch_a_shell(self):
        self.success('git_status')
        self.approve.return_value = False
        self.assertIn('denied', self.call('git_init')['error'])
        self.approve.return_value = True
        with patch('devtonic_suite.workspace_command.run') as shell:
            for command in ('git init -b main', 'gh auth status', 'git add .', 'git commit -m test',
                            'gh repo create example/demo --private --source=. --remote=origin --push',
                            'git push origin main', 'echo ok && git push'):
                self.assertIn('error', self.call('terminal', command=command))
            shell.assert_not_called()
        self.assertFalse((self.root / '.git').exists())
        self.ws._stop.set()
        self.assertIn('error', self.call('git_init'))
        self.assertFalse((self.root / '.git').exists())

    def test_phone_work_runs_real_setup_but_never_offers_a_direct_phone_action(self):
        chat = ChatController(Mock(), approve=Mock(return_value=True))
        studio = Studio(chat)
        self.addCleanup(studio.close)
        studio.choose(self.root)
        self.ws = chat.workspace
        self.ws.factory = open_session
        chat.configure({'suite.env_prompts': True})
        phone = PhoneActions(studio, controls=True, work=True)
        results = []

        def ask(text):
            results.append({s['name'] for s in self.ws.plan.schemas})
            results.append(self.call('git_init'))
            return 'ok'
        self.session.ask.side_effect = ask
        for name in ('git_init', 'git.action', 'github_publish_private'):
            with self.assertRaises(ValueError):
                phone.call(name, {}, admission=nullcontext())
        for action in ('send', 'work'):
            state = phone.call('state', {})['chat']
            phone.call(action, dict(id=state['id'], version=state['version'], text='initialize'), admission=nullcontext())
            deadline = monotonic() + 8
            while self.ws.busy:
                self.assertLess(monotonic(), deadline)
                studio.tick()
                sleep(.005)
        self.assertEqual(results[0], set())
        self.assertIn('error', results[1])
        self.assertLessEqual(TOOLS, results[2])
        self.assertNotIn('start_worker_chain', results[2])
        self.assertTrue(results[3].get('ok'), results)
        self.assertEqual(self.git('symbolic-ref', 'HEAD'), b'refs/heads/main\n')
        self.assertEqual([c.args[4] for c in chat.approve.call_args_list], ['read', 'git_setup'])
        self.assertFalse(self.ws.can_retry)

    def github(self):
        # No installed gh, account, credentials, network, or real transport.
        exe = self.home / ('gh.exe' if os.name == 'nt' else 'gh')
        exe.touch(mode=0o700)
        self.enterContext(patch.object(git_github, '_executable', return_value=exe))
        self.gh = Mock(exe=exe)
        self.gh.accounts.return_value = 'fixture', ['fixture', 'other'], {'fixture', 'other'}
        self.enterContext(patch.object(git_github, '_GitHub', return_value=self.gh))
        self.owner = dict(viewer={'login': 'fixture'}, repositoryOwner={
            'login': 'fixture-org', 'id': 'O_1', '__typename': 'Organization'})
        self.remote = dict(id='R_1', nameWithOwner='fixture-org/sample', visibility='PRIVATE', isPrivate=True)
        self.gh.graphql.side_effect = [self.owner, {'createRepository': {'repository': self.remote}}]

    def test_github_status_projects_only_active_login_after_consent(self):
        self.assertFalse(self.success('github_status')['available'])
        self.github()
        self.approve.reset_mock()
        self.assertEqual(self.success('github_status'), {'ok': True, 'available': True, 'login': 'fixture'})
        self.assertEqual(self.approve.call_args.args[1], 'git_setup')
        self.gh.graphql.assert_not_called()
        self.approve.return_value = False
        denied = self.call('github_status')
        self.assertIn('denied', denied['error'])
        self.assertNotIn('fixture', str(denied))

    def test_private_publish_verifies_owner_visibility_tip_and_installs_only_exact_origin(self):
        head = self.initial()
        self.github()
        self.gh.repository.side_effect = [dict(self.remote, isEmpty=True),
                                          dict(self.remote, isEmpty=False, ref={'target': {'oid': head}})]
        self.approve.reset_mock()
        with patch('devtonic_suite.git_publish._push') as push:
            result = self.success('github_publish_private', owner='fixture-org', name='sample', commit=head)
        push.assert_called_once()
        created = self.gh.graphql.call_args_list[1].args
        self.assertEqual(created[1]['input'], dict(ownerId='O_1', name='sample', visibility='PRIVATE'))
        self.assertEqual(self.gh.repository.call_count, 2)
        self.assertTrue(result['private'])
        self.assertEqual(result['head'], head)
        self.assertEqual(result['url'], 'https://github.com/fixture-org/sample')
        self.assertEqual(self.git('remote', 'get-url', '--push', '--all', 'origin'), (result['url'] + '.git\n').encode())
        self.assertEqual(self.git('rev-parse', '@{upstream}').strip().decode(), head)
        self.assertEqual(self.success('git_status')['head'], head)
        self.assertEqual(self.approve.call_count, 1)
        _, kind, summary, detail = self.approve.call_args.args
        self.assertEqual(kind, 'git_setup')
        for field in ('@fixture', 'fixture-org/sample', 'private', head, 'main', 'app.py', 'Initial import', 'origin'):
            self.assertIn(field, summary + detail)
        self.assertNotIn('test@example.org', str(result))

    def test_publish_rejects_ambiguous_input_existing_origin_and_account_change(self):
        head = self.initial()
        self.github()
        args = dict(owner='fixture-org', name='sample', commit=head)
        self.approve.reset_mock()
        for change in ({'owner': '../bad'}, {'name': 'a/b'}, {'private': False}, {'token': 'not-an-input'},
                       {'name': 'repo.git'}, {'commit': 'a' * 40}, {'branch': 'other'}):
            self.assertIn('error', self.call('github_publish_private', **{**args, **change}))
        self.git('config', 'remote.origin.pushurl', 'https://example.invalid/elsewhere')
        self.assertIn('error', self.call('github_publish_private', **args))
        self.approve.assert_not_called()
        self.git('config', '--unset', 'remote.origin.pushurl')
        self.approve.side_effect = lambda *a: setattr(self.gh.accounts, 'return_value', ('other', [], set())) or True
        self.assertIn('error', self.call('github_publish_private', **args))
        self.approve.assert_called_once()
        self.gh.graphql.assert_not_called()
        self.assertEqual(self.git('remote'), b'')

    def test_case_insensitive_github_owner_does_not_change_the_reviewed_origin(self):
        head = self.initial()
        self.github()
        self.owner['repositoryOwner']['login'] = 'Fixture-Org'
        self.remote['nameWithOwner'] = 'Fixture-Org/sample'
        self.gh.repository.side_effect = [dict(self.remote, isEmpty=True),
                                          dict(self.remote, isEmpty=False, ref={'target': {'oid': head}})]
        with patch('devtonic_suite.git_publish._push') as push:
            result = self.success('github_publish_private', owner='fixture-org', name='sample', commit=head)
        push.assert_called_once()
        self.assertTrue(result['private'])
        self.assertEqual(self.git('remote', 'get-url', 'origin'), b'https://github.com/fixture-org/sample.git\n')

    def test_publish_decline_contacts_no_service_and_rejects_a_repeat(self):
        head = self.initial()
        self.github()
        self.approve.reset_mock()
        self.approve.return_value = False
        args = dict(owner='fixture-org', name='sample', commit=head)
        self.assertIn('denied', self.call('github_publish_private', **args)['error'])
        self.approve.return_value = True
        self.assertIn('error', self.call('github_publish_private', **args))
        self.approve.assert_called_once()
        self.gh.graphql.assert_not_called()
        self.assertEqual(self.git('remote'), b'')

    def test_mismatched_github_readback_never_claims_success_or_adds_origin(self):
        head = self.initial()
        self.github()
        self.gh.repository.return_value = dict(self.remote, isEmpty=True, visibility='PUBLIC', isPrivate=False)
        with patch('devtonic_suite.git_publish._push') as push:
            result = self.call('github_publish_private', owner='fixture-org', name='sample', commit=head)
        self.assertIn('error', result)
        self.assertEqual(self.gh.repository.call_count, 1)
        push.assert_not_called()
        self.assertEqual(self.git('remote'), b'')

    def test_mismatched_remote_head_is_uncertain_not_success(self):
        head = self.initial()
        self.github()
        self.gh.repository.side_effect = [dict(self.remote, isEmpty=True),
                                          dict(self.remote, isEmpty=False, ref={'target': {'oid': 'b' * 40}})]
        with patch('devtonic_suite.git_publish._push') as push:
            result = self.call('github_publish_private', owner='fixture-org', name='sample', commit=head)
        push.assert_called_once()
        self.assertIn('error', result)
        self.assertEqual(self.git('remote'), b'')

    def test_publish_never_uploads_unreviewed_ancestry_or_protected_index(self):
        self.initial()
        self.github()
        self.git('commit', '--allow-empty', '-qm', 'Another change')
        self.approve.reset_mock()
        head = self.git('rev-parse', 'HEAD').strip().decode()
        self.assertIn('error', self.call('github_publish_private', owner='fixture-org', name='sample', commit=head))
        self.approve.assert_not_called()
        self.gh.graphql.assert_not_called()

    def test_queued_turn_cannot_inherit_setup_tools_or_gitignore(self):
        self.assertLessEqual(TOOLS, {s['name'] for s in self.ws.plan.schemas})
        self.ws._pending = ['next']
        done = Event()
        self.session.ask.side_effect = lambda _: done.set() or 'ok'
        with patch('devtonic_suite.workspace.home.check_current'):
            self.ws.start_next()
            self.assertTrue(done.wait(3))
        self.assertFalse(TOOLS & {s['name'] for s in self.ws.plan.schemas})
        self.assertIn('error', self.call('git_init'))
        self.assertIn('error', self.call('write_file', path='.gitignore', content=IGNORE))
        with patch('devtonic_suite.workspace_command.run', return_value=(0, 'ok')) as shell:
            for command in ('git init', 'git add .', 'git commit -m test', 'git remote add origin fixture',
                            'echo ok && git push', 'gh repo create fixture --private'):
                with self.subTest(command=command):
                    self.assertIn('error', self.call('terminal', command=command))
            shell.assert_not_called()
            self.approve.assert_not_called()
            self.success('terminal', command='echo ok')
            shell.assert_called_once()

    def test_independent_local_worker_keeps_its_command_route(self):
        self.ws.plan.bind(self.project, self.approve, Event(), desktop_commands=True, custom_worker=True)
        self.assertFalse(TOOLS & {s['name'] for s in self.ws.plan.schemas})
        with patch('devtonic_suite.workspace_command.run', return_value=(0, 'fixture')) as shell:
            self.success('terminal', command='gh --version')
            shell.assert_called_once()
