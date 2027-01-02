"""Native Git action admission and one-shot PR drafting; no network or accounts."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.desktop import Desktop
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio import Studio, decode


class GitActionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home),
                                                 'HERMES_HOME': str(self.home / 'fixture')}))
        self.root = self.home / 'project'
        self.root.mkdir()
        self.project = Project(self.root)
        self.snap = '4e' * 16

    def request(self, name='git.action', **fields):
        return json.dumps(dict(name=name, token='test', id=4, epoch=2, args=fields))

    def test_bridge_accepts_only_scoped_typed_actions(self):
        for action, args in [('stage', {'group': 'untracked', 'path': 'src/test me.py'}),
                             ('unstage', {'group': 'staged', 'path': 'src/app.py'}),
                             ('commit', {'message': 'Implement a feature'}), ('fetch', {}), ('push', {}),
                             ('pull', {}), ('sync', {}), ('draftPr', {'base': 'main'}),
                             ('createBranch', {'branch': 'feat/topic'}), ('switchBranch', {'branch': 'main'}),
                             ('github', {}), ('login', {}), ('switchAccount', {'login': 'fixture'}),
                             ('logout', {'login': 'fixture'}),
                             ('createPr', dict(base='main', title='Change', body='Details', draft=False, login='fixture')),
                             ('mergePr', dict(number=1, oid='a' * 40, base='main', login='fixture'))]:
            with self.subTest(action=action):
                payload = dict(action=action, snapshot=self.snap, **args)
                self.assertIsNotNone(decode(self.request(**payload), 'test'))
                for extra in ({'pathOverride': '/'}, {'command': 'git push'}, {'confirm': True}, {'args': []},
                              {'snapshot': ''}, {'snapshot': self.snap + '1'}, {'action': ['push']}):
                    self.assertIsNone(decode(self.request(**{**payload, **extra}), 'test'))
        self.assertIsNotNone(decode(self.request(snapshot='', action='init'), 'test'))
        self.assertIsNotNone(decode(self.request('git.review', run=self.snap), 'test'))
        self.assertIsNone(decode(self.request('git.review', run='../old'), 'test'))
        self.assertIsNone(decode(self.request('git.review', run=self.snap, project='/other'), 'test'))
        for extra in [dict(action='mergePr', number=True, oid='a' * 40, base='main', login='fixture'),
                      dict(action='stage', group='staged', path='src.py'), dict(action='init'),
                      dict(action='createPr', base='main', title='title', body='', draft=1, login='fixture')]:
            self.assertIsNone(decode(self.request(snapshot=self.snap, **extra), 'test'))

    def test_gui_serializes_git_and_checks_late_editor_changes_and_switches(self):
        host = Desktop.__new__(Desktop)
        host.__dict__.update(ready=True, closed=False, entry=self.home / 'index.html', signing_in=None,
                             modal=False, dirty=False, writing=False, code_dirty=True, restarting=False, switching=None,
                             state={'epoch': 2, 'chat': {'busy': False, 'pending': []}, 'review': {'locked': False}},
                             view=Mock(), token='test', worker=Mock(), pending=set(), send=Mock())
        host.worker.studio.project = self.project
        host.worker.studio.epoch = 2
        host.view.GetCurrentURL.return_value = host.entry.as_uri()
        host._native = lambda task: task()
        raw = self.request(action='push', snapshot=self.snap)
        host.message(NS(GetString=lambda: raw))
        host.worker.jobs.put.assert_not_called()
        self.assertIn('error', host.send.call_args.args[-1])
        host.code_dirty = False
        host.message(NS(GetString=lambda: raw))
        host.worker.jobs.put.assert_called_once()
        host.git_guard(self.project)
        host.permissions = Mock()
        host.permissions.full_access.return_value = False
        host.permissions.count.return_value = 0
        host.phone = None
        host.message(NS(GetString=lambda: json.dumps(dict(name='access.full', token='test', id=6,
                                                         epoch=2, args={'enabled': False}))))
        host.permissions.set_full_access.assert_called_once_with(self.project, False)
        host.git_guard(self.project)
        host.code_dirty = True
        with self.assertRaises(ProjectError):
            host.git_guard(self.project)
        host.code_dirty = False
        host.worker.studio.project = Project(self.root)
        with self.assertRaises(ProjectError):
            host.git_guard(self.project)
        host.message(NS(GetString=lambda: self.request(action='push', snapshot=self.snap).replace('"id": 4', '"id": 5')))
        host.worker.jobs.put.assert_called_once()
        host.reply(id=4, data=False)
        self.assertFalse(host.pending)

    def test_panel_full_access_covers_git_and_pr_actions_but_not_accounts_or_chat_only(self):
        from devtonic_suite import git_github, git_repository, git_sync, home
        from devtonic_suite.studio_chat import ChatController
        from devtonic_suite.tool_permissions import ToolPermissions

        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        host = Desktop.__new__(Desktop)
        host.__dict__.update(closed=False, modal=False, switching=None, restarting=False, code_dirty=False,
                             writing=True, signing_in=None, pending={4}, _git_pending=4, _native=lambda fn: fn(),
                             permissions=ToolPermissions(), frame=Mock(), wx=Mock())
        studio = Studio(ChatController(approve=host.approve_project), git_host=host)
        host.worker = NS(studio=studio)
        self.addCleanup(studio.close)
        studio.choose(self.project)
        host.permissions.set_full_access(self.project, True)
        decision = self.enterContext(patch('devtonic_suite.desktop.sheets.decision', return_value=False))
        studio.git.repository = Mock()
        studio.git.snapshot = self.snap

        def ask(confirm, check):
            check()
            return confirm('Fixture action?\n\nDetails')

        def panel(action, **args):
            from devtonic_suite.git_actions import perform
            return perform(studio, dict(action=action, snapshot=self.snap, **args))

        self.enterContext(patch.object(git_repository, 'perform', lambda repo, op, args, confirm, check: ask(confirm, check)))
        self.enterContext(patch.object(git_sync, 'synchronize', lambda repo, op, confirm, check, guard: ask(confirm, check)))
        self.enterContext(patch.object(git_github, 'perform', lambda repo, op, args, confirm, check, device: ask(confirm, check)))
        for action in ('stageAll', 'unstageAll', 'fetch', 'pull', 'push', 'sync'):
            self.assertIs(panel(action), True, action)
        self.assertTrue(panel('commit', message='Fixture'))
        self.assertTrue(panel('createBranch', branch='work'))
        self.assertTrue(panel('switchBranch', branch='main'))
        self.assertTrue(panel('createPr', title='Title', body='Change', base='main', draft=False, login='fixture'))
        self.assertTrue(panel('mergePr', number=1, oid='a' * 40, base='main', login='fixture'))
        decision.assert_not_called()
        with patch.object(host.permissions, 'full_access', side_effect=lambda _: host.pending.clear() or True):
            self.assertFalse(panel('push'))
        host.pending.add(4)
        decision.assert_not_called()
        self.assertFalse(panel('login'))
        self.assertFalse(panel('switchAccount', login='fixture'))
        self.assertFalse(panel('logout', login='fixture'))
        studio.chat.workspace.project_access = False
        self.assertFalse(panel('push'))
        studio.chat.workspace.project_access = True
        host.permissions.set_full_access(None, False)
        self.assertFalse(panel('push'))
        self.assertEqual(decision.call_count, 5)

    def test_replaced_workspace_and_invalid_destination_never_dispatch(self):
        studio = Studio()
        self.addCleanup(studio.close)
        studio.choose(self.project)
        with self.assertRaises(ProjectError):
            studio.handle(studio.epoch - 1, 'git.action', dict(snapshot='', action='init'))
        with self.assertRaises(ProjectError):
            studio.handle(studio.epoch, 'git.action', dict(snapshot='', action='init'))
        self.assertFalse((self.root / '.git').exists())

    def test_draft_only_sends_reviewed_stats_once_never_creates_a_pull_request(self):
        from devtonic_suite import git_actions as actions
        draft = 'Handle status\n\n## Summary\n- Check changes.'
        chat = NS(provider='custom', model='local-model', workspace=NS(project_access=True))
        repo = NS(project=self.project, branch='topic')
        session = Mock()
        session.ask.return_value = draft
        approve = Mock(return_value=False)
        check = Mock()
        with (patch.object(actions, 'open_session', return_value=session) as start,
              patch.object(actions.connections, 'runtime_provider', return_value='custom:suite-local'),
              patch.object(actions.accounting, 'record') as record):
            def invoke():
                return actions.draft(repo, 'main', 'One commit\nsrc/app.py | 3 ++-', chat, approve, check)
            self.assertIs(invoke(), False)
            start.assert_not_called()
            approve.return_value = True
            data = invoke()
            self.assertEqual(data['title'], 'Handle status')
            self.assertEqual(data['body'], '## Summary\n- Check changes.')
            self.assertIn('src/app.py | 3 ++-', session.ask.call_args.args[0])
            self.assertIn(session.ask.call_args.args[0], approve.call_args.args[0])
            self.assertIn('custom · local-model', approve.call_args.args[0])
            session.ask.assert_called_once()
            session.close.assert_called_once()
            record.assert_called_once()
            chat.workspace.project_access = False
            with self.assertRaises(ProjectError):
                invoke()
            chat.workspace.project_access = True
            chat.model = 'auto'
            with self.assertRaises(ProjectError):
                invoke()
            session.ask.assert_called_once()

    def test_draft_revalidates_access_and_route_after_session_setup(self):
        from devtonic_suite import git_actions as actions
        chat = NS(provider='custom', model='local-model', workspace=NS(project_access=True))
        repo = NS(project=self.project, branch='topic')
        session = Mock()

        def change_destination(**kwargs):
            chat.model = 'other-model'
            return session

        with (patch.object(actions, 'open_session', side_effect=change_destination),
              patch.object(actions.connections, 'runtime_provider', return_value='custom:suite-local'),
              self.assertRaisesRegex(ProjectError, 'destination changed')):
            actions.draft(repo, 'main', 'Change status', chat, lambda _: True, Mock())
        session.ask.assert_not_called()
        session.close.assert_called_once()

    def test_no_device_code_is_forwarded_to_the_page_and_only_fixed_url_opens(self):
        host = Desktop.__new__(Desktop)
        host._exclusive = lambda task: task()
        host.wx, host.decision, host.send = Mock(), Mock(return_value=True), Mock()
        host.wx.LaunchDefaultBrowser.return_value = True
        self.assertFalse(host.github_device('not a valid code'))
        host.wx.LaunchDefaultBrowser.assert_not_called()
        self.assertTrue(host.github_device('ABCD-1234'))
        host.wx.LaunchDefaultBrowser.assert_called_once_with('https://github.com/login/device')
        self.assertIn('ABCD-1234', host.decision.call_args.args[1])
        host.send.assert_not_called()
