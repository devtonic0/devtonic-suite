"""Headless chat bridge tests. No Agent, user profile, network or GUI."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite import profile, review
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController


class StudioChatTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.config = self.home / '.devtonic' / 'config.yaml'
        self.config.parent.mkdir()
        self.enterContext(patch.dict(os.environ, {
            'HERMES_HOME': str(self.config.parent),
            'DEVTONIC_SUITE_PROVIDER': 'local', 'DEVTONIC_SUITE_MODEL': 'demo',
        }))
        self.path = self.home / 'work'
        self.path.mkdir()
        self.project = Project(self.path)
        self.agent = Mock()
        self.agent.ask.return_value = 'answer'
        self.factory = Mock(return_value=self.agent)
        self.chat = ChatController(self.factory)
        self.chat.reset_project(self.project)
        self.addCleanup(self.chat.close)

    def act(self, action, **args):
        return self.chat.handle('chat.' + action, {'id': self.chat.active, **args})

    def submit(self, action='send', **args):
        return self.act(action, provider=self.chat.provider, model=self.chat.model, **args)

    def send(self, text, **args):
        return self.submit(text=text, **args)

    def drain(self):
        deadline = time.monotonic() + 3
        while self.chat.workspace.busy:
            self.assertLess(time.monotonic(), deadline, 'Agent turn timed out')
            changed = self.chat.tick()
            if not self.chat.workspace.busy:
                self.assertIs(changed, True)
                break
            time.sleep(.005)
        self.assertIs(self.chat.tick(), False)
        return self.chat.state()

    def hold(self, agent=None, answer='late answer'):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def ask(text):
            if not entered.is_set():
                entered.set()
                release.wait(4)
                return answer
            return 'reply: ' + text

        (agent or self.agent).ask.side_effect = ask
        return entered, release

    def request(self, project=None, provider='local'):
        project = project or self.project
        (project.root / 'note.txt').write_bytes(b'selected contents')
        return review.Request(project, provider, 'demo', 'review instructions', (project.read('note.txt'),))

    def test_initial_state_launch_hints_no_implicit_profile_or_project_access(self):
        with patch.object(profile, 'config_path') as config, patch.object(profile, 'read_route') as read:
            with patch.dict(os.environ, DEVTONIC_SUITE_MODEL=''):
                empty = ChatController(self.factory)
            self.assertIsNone(empty.project)
            self.assertEqual((empty.provider, empty.model), ('', ''))
            self.assertEqual(empty.state()['messages'], [])
            self.assertIs(empty.blocked, False)
            with self.assertRaises(ProjectError):
                empty.handle('chat.new', {'id': empty.active})
            empty.reset_project(self.project)
            with self.assertRaises(ProjectError):
                empty.handle('chat.send', {'id': empty.active, 'provider': '', 'model': '', 'text': 'hi'})
            empty.close()
            self.assertEqual((self.chat.provider, self.chat.model), ('local', 'demo'))
            self.chat.reset_project(None)
            with self.assertRaises(ProjectError):
                self.send('hi')
            config.assert_not_called()
            read.assert_not_called()
            self.factory.assert_not_called()

    def test_malformed_or_stale_actions_never_publish_to_another_destination(self):
        current = self.chat.active
        args = {'id': current, 'provider': 'local', 'model': 'demo', 'text': 'first'}
        before = self.chat.state()
        for patch_args in ({'id': True}, {'id': float(current)}, {'id': current + 1}, {'id': [current]},
                           {'text': '   '}, {'text': None}, {'text': '\udfff'}, {'text': {}}, {'text': 'a\x00b'},
                           {'model': 'old'}, {'provider': 'other'}, {'provider': []}, {'interrupt': 'false'}):
            with self.subTest(keys=list(patch_args)), self.assertRaises(ProjectError):
                self.chat.handle('chat.send', args | patch_args)
        for key in args:
            with self.assertRaises(ProjectError):
                self.chat.handle('chat.send', {k: v for k, v in args.items() if k != key})
        for name, payload in (([], args), ('chat.unknown', args), ('chat.send', None), ('chat.send', []),
                              ('chat.route', {'id': current, 'provider': 'a/b', 'model': 'demo'}),
                              ('chat.route', {'id': current, 'provider': 'local', 'model': 1}),
                              ('chat.select', {'id': current, 'target': True}),
                              ('chat.select', {'id': current, 'target': -1})):
            with self.assertRaises(ProjectError):
                self.chat.handle(name, payload)
        self.assertEqual(self.chat.state(), before)
        self.act('route', provider='local', model='second')
        with self.assertRaises(ProjectError):
            self.chat.handle('chat.send', args)
        self.factory.assert_not_called()

    def test_renderer_cannot_turn_a_send_into_phone_work(self):
        self.assertIs(self.chat.state()['remoteWork'], False)
        for field in ('phone_work', 'remoteWork', 'work', 'phone_admission'):
            with self.subTest(field=field), self.assertRaises(ProjectError):
                self.send('unauthorized', **{field: True})
        self.factory.assert_not_called()

    def test_actions_cannot_smuggle_in_files_drafts_or_an_alternate_profile(self):
        with patch.object(profile, 'config_path') as config:
            with self.assertRaises(ProjectError):
                self.act('profile', path='other/config.yaml')
            config.assert_not_called()
        with self.assertRaises(ProjectError):
            self.act('new', draft='not a chat setting')
        with self.assertRaises(ProjectError):
            self.send('question', files=['note.txt'])
        self.factory.assert_not_called()

    def test_invalid_reply_is_not_stored_and_pauses_the_queue(self):
        self.agent.ask.return_value = 'invalid \udfff'
        self.send('first')
        self.send('next')
        state = self.drain()
        self.assertTrue(state['paused'])
        self.assertEqual(state['messages'][-1]['who'], 'system')
        self.assertNotIn('\\udfff', json.dumps(state))
        self.agent.ask.assert_called_once_with('first')

    def test_independent_chats_reuse_only_their_sessions_and_reset_all_on_project_switch(self):
        original, workspace = self.chat.active, self.chat.workspace
        other = Mock()
        other.ask.return_value = 'other answer'
        self.factory.side_effect = [self.agent, other]
        self.send('  one  ')
        first = self.drain()
        self.assertEqual(first['messages'], [{'who': 'user', 'text': 'one'}, {'who': 'hermes', 'text': 'answer'}])
        self.act('new')
        second = self.chat.active
        self.assertNotEqual(original, second)
        self.assertEqual((self.chat.provider, self.chat.model, self.chat.turn), ('local', 'demo', 0))
        self.assertNotIn('one', json.dumps(self.chat.state()))
        with self.assertRaises(ProjectError):
            self.send('stale', id=original)
        self.act('route', provider='other', model='org/next')
        self.send('two')
        self.drain()
        self.act('select', target=original)
        self.assertIs(self.chat.workspace, workspace)
        self.assertEqual(self.chat.state()['messages'], first['messages'])
        self.assertEqual((self.chat.provider, self.chat.model, self.chat.turn), ('local', 'demo', 1))
        self.send('three')
        self.drain()
        self.assertEqual(self.agent.ask.call_args_list, [call('one'), call('three')])
        self.assertEqual(other.ask.call_args_list, [call('two')])
        self.assertEqual(self.factory.call_args_list, [call(project_root=self.path, model='demo', provider='local'),
                                                       call(project_root=self.path, model='org/next', provider='other')])
        self.path.joinpath('new').mkdir()
        self.chat.reset_project(Project(self.path / 'new'))
        self.assertEqual(len(self.chat.state()['chats']), 1)
        self.assertNotIn('other answer', json.dumps(self.chat.state()))
        self.assertEqual(self.chat.state()['messages'], [])
        self.assertNotIn(self.chat.active, (original, second))
        self.agent.close.assert_called_once()
        other.close.assert_called_once()

    def test_eight_chat_limit_close_targets_and_last_chat_gets_a_fresh_id(self):
        ids = [self.chat.active]
        for _ in range(7):
            self.act('new')
            ids.append(self.chat.active)
        with self.assertRaises(ProjectError):
            self.act('new')
        self.assertEqual(len(set(ids)), 8)
        self.act('select', target=ids[3])
        self.send('close me')
        self.drain()
        self.act('close')
        self.agent.close.assert_called_once()
        self.assertEqual(self.chat.active, ids[2])
        with self.assertRaises(ProjectError):
            self.act('select', target=ids[3])
        self.act('new')
        self.assertNotIn(self.chat.active, ids)
        for _ in range(7):
            self.act('close')
        last = self.chat.active
        self.act('close')
        self.assertNotEqual(last, self.chat.active)
        self.assertEqual(len(self.chat.state()['chats']), 1)
        self.assertNotIn('close me', json.dumps(self.chat.state()))

    def test_profile_is_explicit_rechecks_launch_path_and_file_and_requires_fresh_chat(self):
        self.config.write_text('model: {provider: test, default: org/small}\n', encoding='utf-8')
        original = profile.route_version(self.config)
        with patch.object(profile, 'read_route', return_value=(('test', 'old'), original)):
            self.config.write_text('changed', encoding='utf-8')
            with self.assertRaises(ProjectError):
                self.act('profile')
        snapshot = (('test', 'org/small'), profile.route_version(self.config))
        with patch.object(profile, 'read_route', return_value=snapshot) as read:
            with patch.object(profile, 'config_path', return_value=self.path / 'config.yaml'):
                with self.assertRaises(ProjectError):
                    self.act('profile')
                read.assert_not_called()
            with patch.object(profile, 'config_path', side_effect=[self.config, None]):
                with self.assertRaises(ProjectError):
                    self.act('profile')
            self.assertEqual((self.chat.provider, self.chat.model), ('local', 'demo'))
            self.act('profile')
            self.assertEqual((self.chat.provider, self.chat.model), ('test', 'org/small'))
            self.factory.assert_not_called()
            self.send('after opt-in')
            self.drain()
            read.reset_mock()
            with self.assertRaises(ProjectError):
                self.act('profile')
            read.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('ruamel'), 'requires Agent’s ruamel.yaml')
    def test_real_disposable_profile_and_replacement_during_load(self):
        self.config.write_text('model: {provider: test, default: org/small}\nextra: hidden\n', encoding='utf-8')
        read = profile.read_route

        def replace(path):
            snapshot = read(path)
            path.write_text('model: {provider: new, default: other}\n', encoding='utf-8')
            return snapshot

        with patch.object(profile, 'read_route', side_effect=replace):
            with self.assertRaises(ProjectError):
                self.act('profile')
        self.assertEqual(self.chat.model, 'demo')
        self.act('profile')
        self.assertEqual((self.chat.provider, self.chat.model), ('new', 'other'))
        self.assertNotIn(str(self.home), json.dumps(self.chat.state()))
        self.assertNotIn('hidden', json.dumps(self.chat.state()))
        self.factory.assert_not_called()

    def test_opening_waiting_elapsed_stop_paused_retry_and_resume(self):
        opened, start = threading.Event(), threading.Event()
        self.addCleanup(start.set)

        def factory(**kwargs):
            opened.set()
            start.wait(4)
            return self.agent

        self.factory.side_effect = factory
        entered, release = self.hold()
        with patch('devtonic_suite.studio_chat.monotonic', return_value=100) as clock:
            self.send('first')
            self.assertTrue(opened.wait(2))
            self.assertIn('Opening', self.chat.state()['status'])
            start.set()
            self.assertTrue(entered.wait(2))
            clock.return_value = 165
            self.assertTrue(self.chat.tick())
            self.assertFalse(self.chat.tick())
            self.assertEqual(self.chat.state()['elapsed'], 65)
            self.assertIn('Waiting', self.chat.state()['status'])
            self.send('follow up')
            self.assertEqual(self.chat.turn, 1)
            self.assertTrue(self.chat.blocked)
            self.assert_locked()
            self.act('stop')
            self.assertTrue(self.chat.state()['stopping'])
            self.assertTrue(self.chat.workspace.busy)
            self.agent.cancel.assert_called_once_with()
            release.set()
            stopped = self.drain()
            self.assertEqual(stopped['messages'][-1]['who'], 'system')
            self.assertNotIn('late answer', json.dumps(stopped))
            self.assertTrue(self.chat.blocked and stopped['canRetry'] and stopped['paused'])
            self.assert_locked()
            self.submit('retry')
            self.assertEqual(self.chat.state()['elapsed'], 0)
            self.assertEqual(self.drain()['pending'], ['follow up'])
            self.assertTrue(self.chat.state()['paused'])
            self.submit('resume')
            self.assertFalse(self.drain()['paused'])
        self.assertEqual(self.chat.turn, 3)
        self.assertFalse(self.chat.blocked)
        self.assertEqual(self.agent.ask.call_args_list, [call('first'), call('first'), call('follow up')])

    def assert_locked(self):
        for action, args in (('new', {}), ('close', {}), ('route', {'provider': 'other', 'model': 'another'}),
                             ('select', {'target': self.chat.active}), ('profile', {})):
            with self.subTest(action=action), self.assertRaises(ProjectError):
                self.act(action, **args)
        with self.assertRaises(ProjectError):
            self.chat.reset_project(None)
        with self.assertRaises(ProjectError):
            self.chat.send_review(self.request())
        self.assertIs(self.chat.project, self.project)
        self.assertEqual(self.chat.model, 'demo')

    def test_priority_waits_for_return_and_stale_controls_cannot_remove_or_stop_the_next_turn(self):
        entered, release = self.hold()
        self.send('first')
        self.assertTrue(entered.wait(2))
        self.send('second')
        self.send('third')
        old = self.chat.state()['version']
        self.send('urgent', interrupt=True)
        self.assertTrue(self.chat.state()['canStop'])
        self.assertEqual(self.chat.state()['pending'], ['urgent', 'second', 'third'])
        self.assertEqual(self.agent.ask.call_count, 1)
        with self.assertRaises(ProjectError):
            self.send('again', interrupt=True)
        with self.assertRaises(ProjectError):
            self.act('remove', index=0, version=old)
        version = self.chat.state()['version']
        for index in (True, -1, 3, '1'):
            with self.assertRaises(ProjectError):
                self.act('remove', index=index, version=version)
        self.act('remove', index=1, version=version)
        with self.assertRaises(ProjectError):
            self.act('stop', version=version)
        release.set()
        state = self.drain()
        self.assertEqual(self.agent.ask.call_args_list, [call('first'), call('urgent'), call('third')])
        self.assertNotIn('late answer', json.dumps(state))
        self.assertEqual([m['who'] for m in state['messages']], ['user', 'system', 'user', 'hermes', 'user', 'hermes'])
        self.assertFalse(state['canRetry'])

    def test_private_or_stale_prompts_cannot_interrupt_or_queue(self):
        entered, release = self.hold()
        self.send('x' * 9000)
        self.assertTrue(entered.wait(2))
        for priority in (False, True):
            with self.assertRaises(ProjectError):
                self.send('Ｃｏｏｋｉｅ: rejected', interrupt=priority)
            with self.assertRaises(ProjectError):
                self.act('send', provider='other', model='demo', text='stale', interrupt=priority)
        self.assertEqual(self.chat.workspace.pending, ())
        self.agent.cancel.assert_not_called()
        release.set()
        self.assertNotIn('rejected', json.dumps(self.drain()))
        self.agent.ask.assert_called_once_with('x' * 9000)

    def test_failed_cancel_holds_all_prompts_and_never_exposes_adapter_errors(self):
        entered, release = self.hold()
        self.agent.cancel.side_effect = RuntimeError('adapter detail')
        self.send('first')
        self.assertTrue(entered.wait(2))
        self.send('later')
        self.send('priority', interrupt=True)
        self.assertIn('Could not cancel', self.chat.state()['status'])
        release.set()
        state = self.drain()
        self.assertFalse(state['canRetry'])
        self.assertTrue(state['paused'])
        self.assertNotIn('adapter detail', json.dumps(state))
        self.assertNotIn('late answer', json.dumps(state))
        self.assertEqual(self.agent.ask.call_count, 1)
        self.submit('resume')
        self.drain()
        self.assertEqual(self.agent.ask.call_args_list, [call('first'), call('priority'), call('later')])

    def test_error_retry_stays_in_chat_and_route_change_retires_it(self):
        self.agent.ask.side_effect = RuntimeError('provider detail')
        self.send('question')
        self.send('next')
        failed = self.drain()
        self.assertTrue(failed['paused'] and failed['canRetry'])
        self.assertEqual(failed['messages'][-1]['who'], 'system')
        self.assertNotIn('provider detail', json.dumps(failed))
        self.act('remove', index=0, version=failed['version'])
        original = self.chat.active
        self.act('new')
        self.assertFalse(self.chat.state()['canRetry'])
        self.act('select', target=original)
        self.assertTrue(self.chat.state()['canRetry'])
        self.act('route', provider='second', model='new')
        self.assertFalse(self.chat.state()['canRetry'])
        with self.assertRaises(ProjectError):
            self.submit('retry')
        self.assertEqual(self.chat.state()['messages'], failed['messages'])
        self.agent.ask.assert_called_once()

    def test_replaced_project_cannot_receive_followups_or_fresh_text(self):
        entered, release = self.hold()
        self.send('first')
        self.assertTrue(entered.wait(2))
        self.send('later')
        self.path.rename(self.home / 'previous')
        self.path.mkdir()
        release.set()
        paused = self.drain()
        self.assertEqual(paused['pending'], ['later'])
        self.assertTrue(paused['paused'])
        with self.assertRaises(ProjectError):
            self.submit('resume')
        self.act('remove', index=0, version=paused['version'])
        with self.assertRaises(ProjectError):
            self.send('more')
        self.agent.ask.assert_called_once()

    def test_review_reply_is_one_shot_and_only_generic_status_reaches_chat(self):
        request = self.request()
        once = Mock()
        once.ask.return_value = json.dumps({'answer': 'review answer', 'edits': [{'path': 'note.txt', 'text': 'edit'}]})
        self.factory.side_effect = [self.agent, once]
        self.send('before')
        self.drain()
        self.chat.send_review(request)
        self.assertTrue(self.chat.state()['reviewing'])
        self.send('after')
        result = self.drain()
        self.assertTrue(result['paused'])
        turn, reply = self.chat.review_result
        self.assertEqual(turn, 2)
        self.assertIsInstance(reply, review.Reply)
        self.assertEqual(reply.answer, 'review answer')
        self.assertEqual(reply.changes[0].text, 'edit')
        self.assertFalse(result['canRetry'])
        for value in ('review instructions', 'selected contents', 'review answer', 'note.txt'):
            self.assertNotIn(value, json.dumps(result))
        once.ask.assert_called_once_with(request.message)
        once.close.assert_called_once_with()
        self.assertEqual((self.path / 'note.txt').read_bytes(), b'selected contents')
        self.chat.review_result = None
        self.submit('resume')
        self.drain()
        self.assertIsNone(self.chat.review_result)
        self.assertEqual(self.agent.ask.call_args_list, [call('before'), call('after')])

    def test_wrong_project_or_route_malformed_and_cancelled_reviews_cannot_produce_a_reply(self):
        for invalid in (None, self.request(Project(self.path)), self.request(provider='other')):
            with self.assertRaises(ProjectError):
                self.chat.send_review(invalid)
        self.factory.assert_not_called()
        self.agent.ask.return_value = 'unparsed review output'
        self.chat.send_review(self.request())
        self.assertNotIn('unparsed review output', json.dumps(self.drain()))
        self.assertIsNone(self.chat.review_result)
        entered, release = self.hold(answer='{"answer":"discarded review", "edits":[]}')
        self.chat.send_review(self.request())
        self.assertTrue(entered.wait(2))
        self.act('stop')
        release.set()
        state = self.drain()
        self.assertNotIn('discarded review', json.dumps(state))
        self.assertIsNone(self.chat.review_result)
        self.assertFalse(state['canRetry'])
        self.assertTrue(all(m['who'] == 'system' for m in state['messages']))

    def test_close_cancels_without_dispatching_or_closing_a_live_session(self):
        entered, release = self.hold()
        closed = threading.Event()
        self.agent.close.side_effect = closed.set
        self.send('before close')
        self.assertTrue(entered.wait(2))
        self.send('do not start')
        self.chat.close()
        self.agent.cancel.assert_called_once_with()
        self.agent.close.assert_not_called()
        release.set()
        # The native command loop exits at close, so it cannot deliver any more ticks.
        self.assertTrue(closed.wait(1))
        state = self.chat.state()
        self.assertNotIn('late answer', json.dumps(state))
        self.assertFalse(self.chat.blocked)
        self.agent.close.assert_called_once_with()
        self.agent.ask.assert_called_once_with('before close')
        with self.assertRaises(ProjectError):
            self.send('late')
