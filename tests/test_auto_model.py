"""Same-provider prompt routing; a pending prompt is classified only at dispatch."""
import json
import os
from pathlib import Path
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import preferences
from devtonic_suite.project import Project
from devtonic_suite.review import Request
from devtonic_suite.studio_chat import ChatController


TIERS = {'top': 'reason', 'strong': 'code', 'mid': 'general', 'cheap': 'fast', 'enabled': True}


class AutoModelTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        path = home / 'work'
        path.mkdir()
        with patch.dict(os.environ, DEVTONIC_SUITE_PROVIDER='demo', DEVTONIC_SUITE_MODEL='manual'):
            self.chat = ChatController(self.factory)
        self.chat.reset_project(Project(path))
        self.addCleanup(self.chat.close)
        self.sessions = []
        self.calls = []
        self.fail = False
        self.answer = 'done'
        self.chat.configure({'routes': {'demo': TIERS}})

    def factory(self, **args):
        def ask(text):
            self.calls.append((args['provider'], args['model'], text))
            if self.fail:
                raise RuntimeError('stop')
            return self.answer
        session = Mock()
        session.ask.side_effect = ask
        self.sessions.append(session)
        return session

    def handle(self, action='send', **args):
        if action in ('send', 'resume', 'retry'):
            args.update(provider='demo', model='manual')
        self.chat.handle('chat.' + action, dict(id=self.chat.active, version=self.chat.state()['version'], **args))

    def drain(self):
        deadline = monotonic() + 4
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            self.chat.tick()
            sleep(.003)
        return self.chat.state()

    def test_selection_never_changes_provider_or_manual_default(self):
        for prompt, tier in [('Why is it slow?', 'top'), ('refactor this', 'strong'),
                             ('fix this', 'mid'), ('thanks!', 'cheap'), ('ok, debug this', 'top')]:
            self.assertEqual(preferences.route({'demo': TIERS}, 'demo', 'base', prompt), (TIERS[tier], tier))
        for choices in ({}, {'another': TIERS}, {'demo': {**TIERS, 'enabled': False}}):
            self.assertEqual(preferences.route(choices, 'demo', 'base', 'design'), ('base', ''))
        self.assertEqual(preferences.route({'demo': {'enabled': True, 'mid': 'fast'}}, 'demo', 'base', 'design'), ('base', 'top'))

    def test_queued_edits_reclassify_and_model_change_does_not_transfer_history(self):
        self.handle(text='explain the parser')
        self.handle(text='thanks')
        self.handle(text='rewrite it')
        self.handle('edit', index=0, text='investigate that too')
        self.handle(text='ok')
        self.assertEqual(self.chat.state()['actualModel'], 'reason')
        state = self.drain()
        self.assertEqual(self.calls, [('demo', 'reason', 'explain the parser'), ('demo', 'reason', 'investigate that too'),
                                     ('demo', 'code', 'rewrite it'), ('demo', 'fast', 'ok')])
        self.assertEqual(state['model'], 'manual')
        self.assertEqual(state['actualModel'], 'fast')
        self.assertEqual(len(self.sessions), 3)
        self.sessions[0].close.assert_called_once()
        self.assertEqual([message['model'] for message in state['messages'] if message['who'] == 'hermes'],
                         ['reason', 'reason', 'code', 'fast'])
        self.handle('new')
        self.assertFalse(self.chat.state()['messages'])
        self.assertEqual(self.chat.state()['actualModel'], 'manual')
        self.assertEqual(self.chat.state().get('sessionModel'), '')

    def review_after_auto(self):
        self.handle(text='explain the parser')
        self.assertEqual(self.drain()['actualModel'], 'reason')
        self.sessions[0]._history = ['internal history']
        self.sessions[0].provider = 'internal-runtime'
        project = self.chat.project
        (project.root / 'note.txt').write_text('review only')
        request = Request(project, 'demo', 'manual', 'check this', (project.read('note.txt'),))
        self.answer = '{"answer":"reviewed","edits":[]}'
        self.chat.send_review(request)
        state = self.drain()
        self.answer = 'done'
        self.assertEqual((state['status'], state['actualModel'], state['tier']), ('Review ready', 'manual', ''))
        self.assertEqual(state.get('sessionModel'), 'reason')
        self.assertEqual(state['provider'], 'demo')
        public = json.dumps(state)
        for private in ('internal history', 'internal-runtime', 'review only'):
            self.assertNotIn(private, public)
        self.assertEqual(self.calls[-1], ('demo', 'manual', request.message))
        self.sessions[1].close.assert_called_once_with()
        self.sessions[0].close.assert_not_called()

    def test_review_preserves_the_ordinary_auto_session_and_its_history(self):
        self.review_after_auto()
        self.handle(text='explain that again')
        state = self.drain()
        self.assertEqual((state['actualModel'], state['sessionModel']), ('reason', 'reason'))
        self.assertEqual(len(self.sessions), 2)
        self.assertEqual([entry.args[0] for entry in self.sessions[0].ask.call_args_list],
                         ['explain the parser', 'explain that again'])
        self.sessions[0].close.assert_not_called()

    def test_fallback_to_review_model_still_replaces_a_different_auto_session(self):
        self.chat.configure({'routes': {'demo': {'enabled': True, 'top': 'reason'}}})
        self.review_after_auto()
        self.handle(text='fix this')
        state = self.drain()
        self.assertEqual((state['actualModel'], state['sessionModel']), ('manual', 'manual'))
        self.sessions[0].close.assert_called_once_with()
        self.assertEqual(len(self.sessions), 3)
        self.assertEqual(self.calls[-1], ('demo', 'manual', 'fix this'))

    def test_retry_uses_same_model_and_does_not_resume_followups(self):
        self.fail = True
        self.handle(text='plan it')
        self.handle(text='ok')
        self.assertTrue(self.drain()['paused'])
        self.fail = False
        self.handle('retry')
        self.assertEqual(self.drain()['pending'], ['ok'])
        self.assertEqual(self.calls, [('demo', 'reason', 'plan it')] * 2)
        self.handle('resume')
        self.assertEqual(self.drain()['actualModel'], 'fast')
        self.assertEqual(len(self.calls), 3)
