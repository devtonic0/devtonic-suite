"""Reopen the same project without replaying prompts or restoring permissions."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController


class TestRestore(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'demo'
        self.root.mkdir()
        self.answers = Mock()
        self.answers.return_value.ask.return_value = 'Cobalt.'
        self.approve = Mock(return_value=True)
        self.snapshots = {}
        self.start()

    def start(self):
        store = Mock(slot=1)
        store.open.side_effect = lambda project, *, resume=False: deepcopy(self.snapshots.get(project.root, {}))
        store.recent.return_value = [dict(id='a'*32, name='demo', path=str(self.root))]
        store.resolve.side_effect = lambda key: Project(self.root)
        self.chat = ChatController(self.answers, approve=self.approve)
        self.chat.default_route = ('custom', 'demo')
        self.chat.configure({'suite.env_prompts': False})
        self.studio = Studio(self.chat, store=store)
        store.save.side_effect = lambda snapshot: self.snapshots.update({self.studio.project.root: deepcopy(snapshot)})
        self.addCleanup(self.studio.close)
        self.studio.choose(self.root)

    def act(self, action, **kw):
        if action == 'send':
            kw.update(provider=self.chat.provider, model=self.chat.model)
        return self.studio.handle(self.studio.epoch, 'chat.' + action, dict(
            id=self.chat.active, version=self.chat.state()['version'], **kw))

    def drain(self):
        end = monotonic() + 2
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), end)
            self.studio.tick()
            sleep(.002)

    def save(self, **kw):
        return self.studio.handle(self.studio.epoch, 'workspace.view', kw)

    def test_accepted_send_removes_only_its_matching_draft_in_the_same_snapshot(self):
        first = str(self.chat.active)
        self.act('new')
        active = str(self.chat.active)
        self.save(drafts={first: 'keep this', active: '  Send this.\n'})
        previous = self.studio.state()
        self.studio.store.save.reset_mock()
        self.act('send', text='Send this.')
        self.studio.store.save.assert_called_once()
        snapshot = self.snapshots[self.root]
        self.assertEqual(snapshot['chat']['items'][-1]['messages'][-1]['text'], 'Send this.')
        self.assertEqual(snapshot['view']['drafts'], {first: 'keep this'})
        self.assertEqual(self.studio.view['drafts'], {first: 'keep this'})
        self.assertIn(active, previous['workspace']['view']['drafts'])
        self.drain()

    def test_accepted_enqueue_does_not_persist_the_prompt_as_a_draft(self):
        self.act('send', text='First')
        self.save(drafts={str(self.chat.active): 'Next'})
        self.act('send', text='Next')
        self.assertEqual(self.chat.workspace.pending, ('Next',))
        self.assertNotIn('Next', str(self.snapshots[self.root]))
        self.assertFalse(self.studio.view['drafts'])
        self.drain()

    def test_rejected_send_or_newer_text_keeps_the_autosaved_draft(self):
        drafts = {str(self.chat.active): 'First and more'}
        self.save(drafts=drafts)
        with self.assertRaises(ProjectError):
            self.act('send', text='First and more', interrupt=True)
        self.assertEqual(self.studio.view['drafts'], drafts)
        self.act('send', text='First')
        self.drain()
        self.assertEqual(self.snapshots[self.root]['view']['drafts'], drafts)

    def test_restart_recovers_chats_drafts_and_editor_but_not_queues_or_permissions(self):
        first = self.chat.active
        self.act('rename', name='Notes')
        self.act('send', text='Remember a color.')
        self.drain()
        self.save(drafts={str(first): 'First draft'})
        self.act('new')
        second = self.chat.active
        self.act('access', enabled=False)
        self.act('route', provider='custom', model='other')
        self.save(drafts={str(first): 'First draft', str(second): 'Second draft'})
        self.save(editor={'path': 'main.py', 'cursor': 14, 'recent': ['main.py']})
        self.save(layout='{"dockbox":{"mode":"horizontal","children":[]}}')
        self.studio.close()
        self.start()
        state = self.studio.state()
        self.assertEqual(state['workspace']['slot'], 1)
        self.assertEqual(state['workspace']['view']['editor']['cursor'], 14)
        self.assertEqual(state['workspace']['view']['drafts'][str(self.chat.active)], 'Second draft')
        self.assertEqual(state['chat']['model'], 'other')
        self.assertFalse(state['chat']['projectTools'])
        self.assertEqual(len(state['chat']['chats']), 2)
        self.assertEqual(state['chat']['chats'][0]['name'], 'Notes')
        self.act('select', target=state['chat']['chats'][0]['id'])
        self.assertEqual(self.chat.model, 'demo')
        self.assertEqual(self.chat.state()['messages'][-1]['text'], 'Cobalt.')
        self.assertFalse(self.chat.state()['pending'])
        self.assertFalse(self.chat.state()['busy'])
        self.assertFalse(self.chat.workspace.session_model)
        self.assertEqual(self.answers.return_value.ask.call_count, 1)
        self.approve.assert_not_called()
        self.assertEqual(self.chat.state()['contextPairs'], 1)
        self.act('context')
        self.approve.assert_called_once()
        self.assertIn('Cobalt.', self.approve.call_args.args[-1])
        self.assertEqual(self.chat.workspace.resume_history, [('user', 'Remember a color.'), ('assistant', 'Cobalt.')])
        self.act('route', provider='custom', model='other')
        self.assertFalse(self.chat.workspace.resume_history)
        self.assertFalse(self.chat.state()['contextPairs'])

    def test_denied_resume_and_incomplete_turn_cannot_trigger_replay(self):
        self.act('send', text='Blue?')
        self.drain()
        self.act('send', text='Interrupted')
        self.act('send', text='never dispatch')
        self.studio.close()
        self.start()
        self.assertNotIn('never dispatch', str(self.snapshots))
        self.assertFalse(self.chat.blocked)
        self.approve.return_value = False
        self.act('context')
        self.assertFalse(self.chat.workspace.resume_history)
        self.assertNotIn('Interrupted', self.approve.call_args.args[-1])
        self.assertEqual(self.answers.return_value.ask.call_count, 2)

    def test_project_epochs_and_discarded_chats_do_not_cross(self):
        self.act('send', text='Blue?')
        self.drain()
        self.act('new')
        old = self.chat.active
        self.save(drafts={str(old): 'private draft'})
        self.act('close')
        epoch = self.studio.epoch
        other = self.home / 'other'
        other.mkdir()
        self.studio.choose(other)
        self.assertFalse(self.chat.state()['messages'])
        with self.assertRaises(ProjectError):
            self.studio.handle(epoch, 'workspace.view', {'drafts': {str(old): 'wrong folder'}})
        self.studio.choose(self.root)
        self.assertEqual(len(self.chat.state()['chats']), 1)
        self.assertNotIn('private draft', str(self.snapshots))
        self.assertEqual(self.chat.state()['messages'][-1]['text'], 'Cobalt.')

    def test_no_secrets_approval_data_editor_content_or_unchecked_fields(self):
        for fields in ({'drafts': {str(self.chat.active): 'password=not-a-real-value'}},
                       {'drafts': {'999': 'stale'}}, {'drafts': {'1': None}},
                       {'editor': {'path': '../bad', 'recent': [], 'cursor': 0}},
                       {'editor': {'path': '.env', 'recent': [], 'cursor': 0}},
                       {'editor': {'path': 'valid', 'recent': [], 'cursor': 0, 'text': 'unsaved'}},
                       {'layout': '{"arbitrary":true}'}, {'approved': True}):
            with self.subTest(fields=fields), self.assertRaises(ProjectError):
                self.save(**fields)
        self.assertNotIn('not-a-real-value', str(self.snapshots))

    def test_renderer_cannot_supply_a_root_or_inject_a_dialog_grant(self):
        def message(name, args):
            return decode(json.dumps(dict(id=1, token='window', epoch=2, name=name, args=args)), 'window')
        self.assertIsNotNone(message('workspace.recent', {}))
        self.assertIsNotNone(message('workspace.open', {'id': 'a'*32}))
        self.assertIsNotNone(message('workspace.new', {}))
        for name in ('workspace.open', 'workspace.new', 'project.allow', 'workspace.recent', 'workspace.forget'):
            self.assertIsNone(message(name, {'path': '/arbitrary'}))
        self.assertIsNone(message('workspace.open', {'id': '../other'}))
        self.assertIsNone(message('workspace.view', {'history': ['injected']}))

    def test_workspace_consent_cannot_follow_a_replaced_folder(self):
        root = self.home / 'new'
        root.mkdir()
        def replace(_):
            root.rename(self.home / 'previous')
            root.mkdir()
            return True
        self.studio.confirm_history = replace
        with self.assertRaises(ProjectError):
            self.studio.pick(root)
        self.assertEqual(self.studio.project.root, self.root)

    def test_forget_names_the_target_and_duplicate_replies_dont_mutate_prior_views(self):
        state = self.studio.state()
        self.save(drafts={str(self.chat.active): 'a draft'})
        self.assertNotIn('drafts', state['workspace']['view'])
        self.studio.confirm_history = Mock(return_value=False)
        self.studio.handle(self.studio.epoch, 'workspace.forget', {'id': 'a'*32})
        self.assertIn(str(self.root), self.studio.confirm_history.call_args.args[0])
        self.studio.store.forget.assert_not_called()
