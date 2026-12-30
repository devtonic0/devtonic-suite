"""The phone has a small protocol, not a second native bridge."""
from concurrent.futures import Future
from contextlib import nullcontext
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.desktop import Desktop
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.phone_link import PhoneLink
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController


class PhoneActionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=root))
        self.enterContext(patch.dict(os.environ, DEVTONIC_SUITE_PROVIDER='local', DEVTONIC_SUITE_MODEL='demo',
                                     HERMES_HOME=str(root / '.devtonic')))
        self.project = root / 'fixture'
        self.project.mkdir()
        self.agent = Mock()
        self.agent.ask.return_value = 'Reply from desktop'
        self.chat = ChatController(Mock(return_value=self.agent), approve=Mock(return_value=True))
        self.studio = Studio(self.chat)
        self.addCleanup(self.studio.close)
        self.studio.choose(self.project)
        self.channel = PhoneActions(self.studio, controls=True)
        self.original = self.channel.call('state', {})
        self.current = {k: self.original['chat'][k] for k in ('id', 'version')}

    def admitted(self, name, args):
        return self.channel.call(name, args, admission=nullcontext())

    def drain(self):
        deadline = monotonic() + 3
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            self.studio.tick()
            sleep(.005)

    def test_mutation_without_link_authority_cannot_become_a_desktop_send(self):
        args = dict(self.current, text='unauthorized')
        with self.assertRaises(ValueError):
            self.channel.call('send', args)
        with self.assertRaises(ValueError):
            self.studio.phone_action('send', args, None)
        with self.assertRaises(ValueError):
            self.channel.call('new', self.current)
        self.assertFalse(self.chat.workspace.busy)
        self.assertEqual(len(self.chat.state()['chats']), 1)
        self.agent.ask.assert_not_called()

    def test_an_earlier_desktop_session_cannot_replay_a_write_after_restore(self):
        link = PhoneActions(self.studio)
        fresh = link.call('state', {})['chat']
        self.assertEqual(fresh['id'], self.current['id'])
        self.assertEqual(link.call('state', {})['chat']['version'], fresh['version'])
        with self.assertRaises(ValueError):
            link.call('send', dict(self.current, text='stale'), admission=nullcontext())
        self.assertFalse(self.chat.workspace.busy)
        self.agent.ask.assert_not_called()
        self.assertNotEqual(fresh['version'], self.current['version'])
        self.assertLess(fresh['version'], 2**53)
        changed = link.call('new', dict(id=fresh['id'], version=fresh['version']), admission=nullcontext())
        self.assertNotEqual(changed['chat']['id'], fresh['id'])

    def test_chat_send_is_tool_free_and_preserves_desktop_drafts(self):
        self.studio.view['drafts'] = {str(self.chat.active): 'Hi there'}
        self.assertTrue(self.chat.workspace.project_access)
        self.assertTrue(self.original['chat']['canSend'])
        sent = self.admitted('send', {**self.current, 'text': 'Hi there'})
        self.assertTrue(sent['chat']['busy'])
        self.assertTrue(self.chat.workspace.phone_turn)
        self.assertFalse(sent['chat']['canSend'])
        self.assertTrue(self.studio.view['drafts'])
        self.drain()
        self.assertTrue(self.chat.workspace.project_access)
        self.assertEqual(self.channel.call('state', {})['chat']['messages'][-1],
                         {'who': 'hermes', 'text': 'Reply from desktop'})
        with self.assertRaises(ValueError):
            self.admitted('send', {**self.current, 'text': 'duplicate'})
        self.agent.ask.assert_called_once_with('Hi there')

    def linked_host(self):
        host = Desktop.__new__(Desktop)
        host.worker = SimpleNamespace(studio=self.studio, jobs=Queue())
        host.closed = host.restarting = host.writing = host.modal = False
        host.signing_in = host.switching = None
        host.pending = set()
        host.wx = SimpleNamespace(CallAfter=lambda fn, *args, **kwargs: fn(*args, **kwargs))
        host.reply = host.deliver = Mock()
        host.state = self.studio.state()
        link = host.phone = PhoneLink('wss://example.test', bool, dict)
        link._status = 'linked'  # Already admitted by the transport. No network.
        return host

    def test_project_decision_restricts_phone_polls_and_pause_reply_until_closed(self):
        host = self.linked_host()
        run = dict(id='ac' * 16, revision=1, status='running', labels=['one', 'two'], results=[], phase='Review')
        self.studio.chains = Mock(state={'error': '', 'runs': [run]})
        self.studio.chains.control.side_effect = lambda *_: run.update(status='pausing', revision=2)

        def request(name='state', **args):
            result = Future()
            host.queue_phone(host.phone, self.channel, name, args, result)
            host.worker.jobs.get_nowait()()
            return result.result(timeout=1)

        self.assertTrue(request()['chat']['canSend'])
        host.modal = host._project_decision = True
        running = request()
        self.assertTrue(running['workers'][0]['canPause'])
        paused = request('workerPause', **self.current, run=run['id'], revision=1)
        self.assertEqual(paused['workers'][0]['status'], 'pausing')
        for source, view in [('running', running), ('pause reply', paused), ('poll', request())]:
            with self.subTest(source=source):
                self.assertTrue(view['workers'][0]['canStop'])
                self.assertFalse(view['workers'][0]['canResume'])
                self.assertFalse(view['chat']['canSend'])
                self.assertIn('computer', view['chat']['sendReason'])

        host.modal = host._project_decision = False
        restored = request()
        self.assertTrue(restored['chat']['canSend'])
        self.assertEqual(restored['chat']['sendReason'], '')
        self.assertTrue(restored['workers'][0]['canResume'])

    def test_desktop_unlink_during_final_project_check_prevents_phone_turn(self):
        host = self.linked_host()
        link = host.phone
        entered, release = Event(), Event()
        check = self.chat._check_project

        def checking():
            entered.set()
            release.wait(4)
            return check()

        result = Future()
        host.queue_phone(link, self.channel, 'send', {**self.current, 'text': 'Do not send'}, result)
        with patch.object(self.chat, '_check_project', checking):
            worker = Thread(target=host.worker.jobs.get_nowait())
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                host.end_phone()
                self.assertEqual(link.status(), 'closed')
                self.assertFalse(release.is_set())
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(result.exception(timeout=1), ValueError)
        self.assertFalse(self.chat.workspace.busy)
        self.assertEqual(self.chat.state()['messages'], [])
        self.agent.ask.assert_not_called()
        self.assertFalse(host.pending)

    def test_stop_new_and_select_are_bound_to_active_version(self):
        release = Event()
        self.addCleanup(release.set)
        self.agent.ask.side_effect = lambda _: release.wait(2) and 'reply'
        active = self.admitted('send', {**self.current, 'text': 'hold'})['chat']
        with self.assertRaises(ValueError):
            self.admitted('stop', self.current)
        self.admitted('stop', {'id': active['id'], 'version': active['version']})
        release.set()
        self.drain()
        current = self.channel.call('state', {})['chat']
        new = self.admitted('new', {'id': current['id'], 'version': current['version']})['chat']
        self.assertNotEqual(new['id'], active['id'])
        self.assertEqual(len(new['chats']), 2)
        old = self.admitted('select', {'id': new['id'], 'version': new['version'], 'target': active['id']})
        self.assertEqual(old['chat']['id'], active['id'])

    def test_phone_explains_disabled_sends_and_leaves_the_desktop_progress_edit_intact(self):
        self.chat.workspace.resume_history = [('user', 'local context')]
        locked = self.channel.call('state', {})['chat']
        self.assertFalse(locked['canSend'])
        self.assertIn('context', locked['sendReason'].lower())
        self.chat.workspace.resume_history = []
        (self.project / 'devtonic-progress.json').write_text(json.dumps({'version': 1, 'items': [
            {'title': 'Completed', 'done': True}, {'title': 'Check the change', 'done': False}]}))
        insights = self.studio.insights
        original = insights.handle('progress.load', {})
        view = self.channel.call('state', {})
        self.assertTrue(view['chat']['canSend'])
        self.assertEqual(view['tasks'], {'count': 2, 'done': 1, 'items': [
            {'text': 'Check the change', 'status': 'pending'}, {'text': 'Completed', 'status': 'completed'}]})
        self.assertEqual(insights.handle('progress.save', {'revision': original['revision'], 'items': []})['items'], [])

    def test_phone_does_not_offer_send_when_the_desktop_has_lost_its_route(self):
        from devtonic_suite.project import ProjectError
        self.studio.setup = Mock()
        with patch('devtonic_suite.home.check_current'), patch.object(
                self.studio, '_check_route', side_effect=ProjectError('private diagnostic')):
            chat = self.channel.call('state', {})['chat']
            self.assertFalse(chat['canSend'])
            self.assertIn('connection', chat['sendReason'])
            self.assertNotIn('private diagnostic', str(chat))
            with self.assertRaises(ValueError):
                self.admitted('send', dict(self.current, text='not admitted'))
        self.agent.ask.assert_not_called()

    def test_phone_sees_bounded_saved_tasks_not_notes_or_hidden_attributes(self):
        tasks = [{'text': 'Work ' + str(i), 'done': i < 12, 'details': 'hidden attribute'} for i in range(130)]
        data = {'todos': tasks, 'notes': 'hidden notes'}
        (self.project / 'devtonic.config.json').write_text(json.dumps(data))
        view = self.channel.call('state', {})
        self.assertNotIn('hidden', json.dumps(view))
        self.assertEqual((view['tasks']['done'], view['tasks']['count']), (12, 130))
        self.assertEqual(view['tasks']['items'][0], {'text': 'Work 12', 'status': 'pending'})
        self.assertLessEqual(len(view['tasks']['items']), 100)
        self.assertNotIn('tasks', PhoneActions(self.studio, controls=False).call('state', {}))

    def test_remote_history_never_becomes_a_tool_capable_session(self):
        self.chat.configure({'suite.env_prompts': True})
        self.agent.ask.return_value = 'DEVTONIC_ENV_REQUEST: EXAMPLE_NAME'
        for text in ('Hello from mobile', 'Follow up'):
            state = self.channel.call('state', {})['chat']
            self.admitted('send', dict(id=state['id'], version=state['version'], text=text))
            self.drain()
            self.assertIsNone(self.chat.take_request())
        self.assertEqual(self.chat._factory.call_count, 1)
        self.agent.ask.return_value = 'New local reply'
        self.chat.handle('chat.send', dict(id=self.chat.active, text='From the computer',
                                          provider=self.chat.provider, model=self.chat.model))
        self.drain()
        self.assertEqual(self.chat._factory.call_count, 2)
        self.assertFalse(self.chat.workspace.phone_turn)
        self.assertTrue(self.chat.workspace.project_access)
        rows = self.chat.snapshot()['items'][0]['messages']
        self.assertTrue(rows[0].get('remote'))
        self.assertTrue(rows[2].get('remote'))
        self.assertNotIn('remote', rows[4])
        self.chat.reset_project(self.studio.project)
        self.chat.restore({'active': 1, 'items': [dict(id=1, turn=3, name='Demo', messages=rows, ask=True,
                                                      provider=self.chat.provider, model=self.chat.model)]})
        self.assertEqual(self.chat.state()['contextPairs'], 1)

    def test_no_confused_deputy_even_with_an_authenticated_device(self):
        for action, args in [('app.restart', {}), ('permissions.full', {}), ('terminal', {}),
                             ('google.gmail.send', {}), ('chat.access', {'enabled': True}), ('state', {'raw': 1}),
                             ('select', {**self.current, 'target': True}), ('send', dict(self.current, text='x', model='other')),
                             ('send', dict(self.current, text='x', id=True)), ('send', dict(self.current, text='x' * 8001)),
                             ('send', dict(self.current, text=' ')), ('send', dict(self.current, text='password=fixture'))]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.admitted(action, args)
        self.assertFalse(self.agent.ask.called)
        self.studio.choose(self.project)
        with self.assertRaises(ValueError):
            self.channel.call('state', {})

    def test_replaced_folder_revokes_access_to_chats_and_mission(self):
        self.project.rename(self.project.with_name('other'))
        self.project.mkdir()
        with self.assertRaises(ValueError):
            self.channel.call('state', {})

    def test_projection_omits_private_state_and_bounds_large_history(self):
        self.studio.view['drafts'] = {'1': 'private draft'}
        self.chat._chat.messages = [{'who': 'hermes', 'text': '😀' * 10000, 'stats': 'private stat'}] * 120
        self.chat._chat.messages += [{'who': 'user', 'text': 'password=fixture'}, {'who': 'tool', 'text': 'raw'}]
        self.chat._chat.plan = [{'content': 'Public task', 'status': 'completed', 'id': 'internal'}]
        doc = {'phases': [{'name': 'Ship', 'status': 'active'}], 'notes': 'private note',
               'todos': [{'text': 'Ship this', 'done': False}]}
        (self.project / 'devtonic.config.json').write_text(json.dumps(doc), encoding='utf-8')
        data = self.channel.call('state', {})
        encoded = json.dumps(data)
        self.assertLess(len(encoded), 250000)
        for value in ['private', 'password=', 'internal', 'raw', str(self.project)]:
            self.assertNotIn(value, encoded)
        self.assertEqual(data['mission']['upNext'], ['Ship this'])
        self.assertEqual(data['mission']['phases'], [{'title': 'Ship', 'status': 'active'}])
        self.assertEqual(data['chat']['plan'], [{'text': 'Public task', 'status': 'completed'}])
        self.assertTrue(data['chat']['messages'])
