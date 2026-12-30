"""Desktop consent boundaries, using only a disposable Suite profile and project."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, workspace_store
from devtonic_suite.desktop import Desktop
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.tool_permissions import ToolPermissions


class ConsentScopeTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {k: os.environ[k] for k in (
            'PATH', 'SYSTEMROOT', 'TMPDIR', 'TMP', 'TEMP') if k in os.environ}, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        root = user / 'demo'
        root.mkdir()
        self.project = Project(root)
        self.scope = self.project, 'local', 'fixture'
        self.host = h = Desktop.__new__(Desktop)
        h.permissions = ToolPermissions()
        h._native = lambda fn: fn()
        h.decision = Mock(return_value=False)
        h.writing = h.modal = h.closed = False
        h.signing_in = h.phone = None
        h.pending = set()
        h.state = {'chat': {'busy': False, 'pending': []}, 'review': {'locked': False}}
        h.worker = NS(studio=NS(project=self.project, epoch=3))
        h.reply = Mock()

    def act(self, chat, action, **args):
        chat.handle('chat.' + action, dict(id=chat.active, version=chat.state()['version'], **args))

    def restored_chat(self, enabled, approve):
        chat = ChatController(approve=approve)
        self.addCleanup(chat.close)
        chat.reset_project(self.project)
        chat.restore({'active': 7, 'items': [dict(
            id=7, name='Saved chat', turn=1, ask=enabled, provider='local', model='fixture',
            messages=[dict(who='user', text='Which color?'),
                      dict(who='hermes', text='Blue.', provider='local', model='fixture')])]})
        self.act(chat, 'context')
        return chat

    def restored(self, enabled, approve):
        return self.restored_chat(enabled, approve).workspace.resume_history

    def test_chat_only_always_previews_and_accepts_only_an_explicit_once(self):
        h = self.host
        for mode in ('full', 'saved', 'neither'):
            h.permissions.set_full_access(self.project, mode == 'full')
            if mode == 'saved':
                h.permissions.remember(*self.scope, 'context')
            else:
                h.permissions.clear(self.project)
            for answer in (False, 'always', True):
                with self.subTest(mode=mode, answer=answer):
                    h.decision.reset_mock()
                    h.decision.return_value = answer
                    history = self.restored(False, h.approve_project)
                    self.assertEqual(bool(history), answer is True)
                    h.decision.assert_called_once()
                    self.assertIn('Blue.', h.decision.call_args.args[1])
                    self.assertNotIn('Always allow', str(h.decision.call_args))
                    self.assertFalse(h.decision.call_args.kwargs.get('always'))
                    self.assertEqual(h.permissions.count(self.project), int(mode == 'saved'))

    def test_project_enabled_context_keeps_saved_rules_and_positional_callbacks(self):
        self.host.permissions.remember(*self.scope, 'context')
        self.assertTrue(self.restored(True, self.host.approve_project))
        self.host.decision.assert_not_called()
        self.assertTrue(self.restored(True, lambda *args: args[-2] and 'Blue.' in args[-1]))

    def auto_context(self, mode):
        h = self.host
        h.permissions.set_full_access(self.project, mode == 'full')
        if mode == 'saved':
            h.permissions.remember(*self.scope, 'context')
        h.decision.reset_mock()
        chat = self.restored_chat(True, h.approve_project)
        h.decision.assert_not_called()
        self.assertEqual(chat.workspace.resume_history, [('user', 'Which color?'), ('assistant', 'Blue.')])
        return chat

    def send(self, chat):
        # Exercise the desktop worker's real resume/ask boundary without loading Agent.
        studio = NS(StudioSession=Mock())
        session = studio.StudioSession.return_value
        session.ask.return_value = 'Reply.'
        chat.configure({'suite.env_prompts': False})
        with patch.dict(sys.modules, {'devtonic_suite.studio_agent': studio}), \
                patch('devtonic_suite.connections.runtime_provider', return_value='local'):
            self.act(chat, 'send', provider='local', model='fixture', text='Next prompt')
            deadline = monotonic() + 3
            while chat.workspace.busy:
                self.assertLess(monotonic(), deadline)
                chat.tick()
                sleep(.002)
        session.ask.assert_called_once_with('Next prompt')
        self.assertEqual(chat.state()['status'], 'Reply received')
        return session

    def test_switch_to_chat_only_does_not_send_auto_approved_history(self):
        for mode in ('full', 'saved'):
            with self.subTest(mode=mode):
                chat = self.auto_context(mode)
                self.act(chat, 'access', enabled=False)
                session = self.send(chat)
                session.resume.assert_not_called()
                self.host.decision.assert_not_called()
                self.act(chat, 'access', enabled=True)
                self.act(chat, 'access', enabled=False)
                session.close.assert_not_called()
                self.assertEqual(chat.state()['sessionModel'], 'fixture')
                self.assertEqual(chat.state()['contextPairs'], 0)

    def test_switch_to_chat_only_requires_fresh_once_for_the_same_pairs(self):
        h = self.host
        for mode in ('full', 'saved'):
            with self.subTest(mode=mode):
                chat = self.auto_context(mode)
                for enabled in (False, True, False):
                    self.act(chat, 'access', enabled=enabled)
                    state = chat.state()
                    self.assertIs(state['projectTools'], enabled)
                    self.assertFalse(state['contextReady'])
                    self.assertEqual(chat.workspace.resume_history, [])
                    self.assertEqual(state['contextPairs'], 1)
                h.decision.assert_not_called()
                for answer in (False, True):
                    h.decision.reset_mock()
                    h.decision.return_value = answer
                    self.act(chat, 'context')
                    h.decision.assert_called_once()
                    self.assertIn('User:\nWhich color?\n\nAssistant:\nBlue.', h.decision.call_args.args[1])
                    self.assertFalse(h.decision.call_args.kwargs.get('always'))
                    self.assertIs(chat.state()['contextReady'], answer)
                    self.assertEqual(chat.state()['contextPairs'], int(not answer))
                session = self.send(chat)
                session.resume.assert_called_once_with([('user', 'Which color?'), ('assistant', 'Blue.')])
                self.assertFalse(chat.state()['contextReady'])
                self.assertIs(h.permissions.full_access(self.project), mode == 'full')
                self.assertEqual(h.permissions.count(self.project), int(mode == 'saved'))

    def request(self, name):
        self.host.access_request(NS(name=name, epoch=3, id=5, args={}))
        return self.host.reply.call_args.kwargs

    def test_phone_status_and_unlink_survive_permission_errors_without_reviving_full(self):
        h = self.host
        for method in ('count', 'full_access'):
            with self.subTest(method=method):
                h.permissions.set_full_access(self.project, True)
                link = Mock()
                link.status.return_value = 'linked'
                h.pair_phone = lambda: setattr(h, 'phone', link)
                with patch.object(h.permissions, method, side_effect=ProjectError('private details')):
                    for name in ('phone.pair', 'access.status', 'phone.unlink'):
                        phone = 'closed' if name == 'phone.unlink' else 'linked'
                        scope = dict(work=False, windows=False) if phone == 'linked' else {}
                        self.assertEqual(self.request(name), dict(id=5, data=dict(
                            full=False, count=None, phone=phone, **scope)))
                    link.close.assert_called_once()
                self.assertFalse(h.permissions.full_access(self.project))
                self.assertFalse(h.permissions.allows(*self.scope, 'edit'))

    def test_invalid_status_values_also_drop_live_full_access(self):
        h = self.host
        h.phone = Mock()
        h.phone.status.return_value = 'reconnecting'
        for method, result in [('full_access', 1), ('count', None), ('count', -1)]:
            with self.subTest(method=method, result=result):
                h.permissions.set_full_access(self.project, True)
                with patch.object(h.permissions, method, return_value=result):
                    self.assertEqual(self.request('access.status')['data'],
                                     dict(full=False, count=None, phone='reconnecting', work=False, windows=False))
                self.assertFalse(h.permissions.full_access(self.project))

    def approve(self, kind='read', detail='preview'):
        return self.host.approve_project(self.project, 'Chat', 'local', 'fixture', kind, 'Review', detail)

    def test_missing_birth_allows_only_a_validated_once_decision(self):
        h = self.host
        h.permissions.set_full_access(self.project, True)
        with patch.object(workspace_store, '_birth', return_value=0):
            for answer in (False, 'always', True):
                h.decision.return_value = answer
                self.assertIs(self.approve(), answer is True)
                self.assertIn('preview', h.decision.call_args.args[1])
                self.assertNotIn('Always allow', str(h.decision.call_args))
                self.assertFalse(h.decision.call_args.kwargs.get('always'))
            self.assertEqual(h.decision.call_count, 3)
            with self.assertRaises(ProjectError):
                h.permissions.remember(*self.scope, 'read')
            with self.assertRaises(ProjectError):
                h.permissions.set_full_access(self.project, True)
        self.assertFalse(h.permissions.full_access(self.project))
        self.assertEqual(h.permissions.count(self.project), 0)

    def test_no_birth_does_not_relax_scope_or_profile_validation(self):
        self.host.decision.return_value = True
        with patch.object(workspace_store, '_birth', return_value=0):
            with self.assertRaises(ProjectError):
                self.approve('terminal', 'not argv')
            with patch.dict(os.environ, HERMES_HOME=str(self.profile / 'wrong')), self.assertRaises(ProjectError):
                self.approve()
            self.project.root.rename(self.project.root.with_name('previous'))
            self.project.root.mkdir()
            with self.assertRaises(ProjectError):
                self.approve()
        self.host.decision.assert_not_called()

    def test_once_rechecks_the_profile_after_the_native_prompt(self):
        config = self.profile / 'config.yaml'

        def change(*args, **kwargs):
            config.write_bytes(config.read_bytes() + b'\n')
            return True

        self.host.decision.side_effect = change
        for birth in (123, 0):
            with self.subTest(birth=birth), patch.object(workspace_store, '_birth', return_value=birth):
                home.initialize()
                with self.assertRaises(ProjectError):
                    self.approve()
        self.assertEqual(self.host.decision.call_count, 2)

    def test_corrupt_rules_are_not_an_invitation_to_approve_once(self):
        h = self.host
        h.permissions.remember(*self.scope, 'read')
        h.permissions.set_full_access(self.project, True)
        path, = (self.profile / 'tool-permissions').glob('*.json')
        original = path.read_bytes()
        path.write_bytes(b'{}')
        h.decision.return_value = True
        with self.assertRaises(ProjectError):
            self.approve()
        h.decision.assert_not_called()
        path.write_bytes(original)
        self.assertFalse(h.permissions.full_access(self.project))
