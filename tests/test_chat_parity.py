"""Conversation organization and waiting prompts, without a provider or a live profile."""
from pathlib import Path
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite.project import ProjectError
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController


class ChatParityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=root))
        self.path = root / 'work'
        self.path.mkdir()
        self.agent = Mock()
        self.agent.ask.return_value = 'reply'
        with patch('devtonic_suite.studio_chat.route_defaults', return_value=('local', 'demo')):
            self.chat = ChatController(Mock(return_value=self.agent))
        self.addCleanup(self.chat.close)
        self.studio = Studio(self.chat)
        self.studio.choose(self.path)

    def act(self, action, **args):
        state = self.chat.state()
        scope = {'id': state['id'], 'version': state['version']}
        self.studio.handle(self.studio.epoch, 'chat.' + action, scope | args)

    def submit(self, action='send', **args):
        self.act(action, provider='local', model='demo', **args)

    def drain(self):
        deadline = monotonic() + 3
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            self.studio.tick()
            sleep(.002)
        return self.chat.state()

    def queue(self):
        # Only a tick can release the foreground slot, even if ask already returned.
        for text in ('active', 'second', 'third', 'fourth'):
            self.submit(text=text)

    def test_rename_keeps_identity_history_and_route_local_to_the_project(self):
        self.submit(text='only in the first conversation')
        before = self.drain()
        self.act('rename', name='  Release notes  ')
        renamed = self.chat.state()
        self.assertEqual(renamed['chats'], [{'id': before['id'], 'name': 'Release notes'}])
        self.assertEqual(renamed['version'], before['version'] + 1)
        self.act('new')
        self.assertEqual(self.chat.state()['messages'], [])
        with self.assertRaises(ProjectError):
            self.act('rename', id=before['id'], name='stale')
        self.act('select', target=before['id'])
        self.assertEqual(len(self.chat.state()['chats']), 2)
        self.assertEqual(self.chat.state()['chats'][0], renamed['chats'][0])
        for key in ('id', 'messages', 'turn', 'provider', 'model'):
            self.assertEqual(self.chat.state()[key], renamed[key])
        self.studio.choose(self.path)
        self.assertNotIn('Release notes', str(self.chat.state()))

    def test_titles_are_public_single_line_text_and_require_fresh_scope(self):
        before = self.chat.state()
        for name in ('', ' ', None, True, 'a' * 81, 'a\nb', 'a\x00b', '\udfff', 'a\u202eb', 'Ｃｏｏｋｉｅ: rejected'):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                self.act('rename', name=name)
        for args in ({'version': 0}, {'version': True}, {'target': self.chat.active}):
            with self.assertRaises(ProjectError):
                self.act('rename', name='Title', **args)
        with self.assertRaises(ProjectError):
            self.chat.handle('chat.rename', {'id': self.chat.active, 'name': 'Title'})
        self.assertEqual(self.chat.state(), before)
        self.studio.choose(None)
        with self.assertRaises(ProjectError):
            self.act('rename', name='No folder')

    def test_edit_and_move_affect_actual_dispatch_not_active_prompt_or_transcript(self):
        self.queue()
        before = self.chat.state()
        self.act('edit', index=1, text='  new\nthird  ')
        self.act('move', index=1, target=0)
        state = self.chat.state()
        self.assertEqual(state['version'], before['version'] + 2)
        self.assertEqual(state['pending'], ['new\nthird', 'second', 'fourth'])
        self.assertEqual(state['messages'], before['messages'])
        self.assertFalse(self.drain()['pending'])
        self.assertEqual(self.agent.ask.call_args_list, [call('active'), call('new\nthird'), call('second'), call('fourth')])

    def test_stale_invalid_and_private_edits_do_not_mutate_or_interrupt(self):
        self.queue()
        before = self.chat.state()
        with self.assertRaises(ProjectError):
            self.act('rename', name='Busy')
        for text in ('', '  ', None, '\udfff', 'a\x00b', 'Ｃｏｏｋｉｅ: rejected'):
            with self.assertRaises(ProjectError):
                self.act('edit', index=0, text=text)
        for target in (False, -1, 0, 3, '1'):
            with self.assertRaises(ProjectError):
                self.act('move', index=0, target=target)
        for action, args in (('edit', {'text': 'try'}), ('move', {'target': 1})):
            with self.assertRaises(ProjectError):
                self.chat.handle('chat.' + action, {'id': before['id'], 'index': 0, **args})
            for invalid in ({'index': True}, {'index': -1}, {'index': 3}, {'id': 0}, {'version': False},
                            {'version': before['version'] - 1}, {'interrupt': True}, {'provider': 'other'}):
                with self.subTest(action=action, invalid=invalid), self.assertRaises(ProjectError):
                    self.act(action, **({'index': 0} | args | invalid))
        self.assertEqual(self.chat.state(), before)
        self.act('remove', index=0)
        with self.assertRaises(ProjectError):
            self.act('edit', version=before['version'], index=0, text='wrong row')
        self.agent.cancel.assert_not_called()
        self.drain()

    def test_interrupt_pins_replacement_and_stop_retry_keep_followups_paused(self):
        self.queue()
        self.submit(text='priority', interrupt=True)
        for index, target in ((0, 1), (1, 0)):
            with self.assertRaises(ProjectError):
                self.act('move', index=index, target=target)
        with self.assertRaises(ProjectError):
            self.act('edit', index=0, text='not authorized to replace')
        self.act('move', index=2, target=1)
        self.act('stop')
        self.assertTrue(self.drain()['paused'])
        self.act('edit', index=0, text='revised')
        self.act('move', index=0, target=1)
        self.submit('retry')
        paused = self.drain()
        self.assertEqual(paused['pending'], ['third', 'revised', 'second', 'fourth'])
        self.assertTrue(paused['paused'])
        self.assertEqual(self.agent.ask.call_args_list[-1], call('active'))
        self.submit('resume')
        self.assertFalse(self.drain()['paused'])
        self.assertEqual(self.agent.ask.call_args_list[-4:], [call(text) for text in paused['pending']])

    def test_workspace_rejects_aliases_for_the_pinned_replacement(self):
        self.queue()
        self.submit(text='priority', interrupt=True)
        ws = self.chat.workspace
        before = ws.pending
        for index in (-len(before), True, len(before)):
            with self.subTest(index=index), self.assertRaises(ProjectError):
                ws.edit(index, 'wrong')
            with self.subTest(index=index), self.assertRaises(ProjectError):
                ws.move(index, 2)
        self.assertEqual(ws.pending, before)
        self.act('move', index=2, target=1)
        self.drain()
        self.assertEqual(self.agent.ask.call_args_list[-4:], [call('priority'), call('third'), call('second'), call('fourth')])

    def test_interrupted_automatic_start_unpins_priority_when_the_project_returns(self):
        self.queue()
        self.submit(text='priority', interrupt=True)
        moved = self.path.rename(self.path.with_name('away'))
        state = self.drain()
        self.assertTrue(state['paused'])
        self.assertEqual(state['pending'][0], 'priority')
        moved.rename(self.path)
        self.act('edit', index=0, text='recovered')
        self.act('move', index=0, target=1)
        self.assertEqual(self.chat.state()['pending'], ['second', 'recovered', 'third', 'fourth'])
        self.assertTrue(self.chat.state()['paused'])

    def test_project_replacement_allows_removal_but_not_edit_or_reorder(self):
        self.queue()
        self.path.rename(self.path.with_name('old'))
        self.path.mkdir()
        with self.assertRaises(ProjectError):
            self.act('edit', index=0, text='another')
        with self.assertRaises(ProjectError):
            self.act('move', index=0, target=1)
        self.assertTrue(self.drain()['paused'])
        self.act('remove', index=1)
        self.assertEqual(self.chat.state()['pending'], ['second', 'fourth'])
