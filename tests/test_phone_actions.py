"""The phone has a small protocol, not a second native bridge."""
from concurrent.futures import Future
from contextlib import nullcontext
import json
import os
from pathlib import Path
from queue import Queue
import sys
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

    def test_single_window_draft_scope_changes_when_a_reopened_desktop_reuses_a_chat_id(self):
        host = Desktop.__new__(Desktop)
        host.phone = PhoneLink('wss://example.test', bool, dict)
        host.phone.work = self.channel.work = True
        host._phone_windows = None
        host._submit_phone = lambda link, actions, name, args: actions.call(name, args)

        def read(actions):
            data = host._dispatch_phone(host.phone, actions, 'state', {})
            self.assertNotIn('window', data)
            self.assertNotIn('windows', data)
            self.assertIn('work', data)
            return data

        initial = read(self.channel)
        for _ in range(2):
            self.chat.handle('chat.new', {'id': self.chat.active})
        before = read(self.channel)
        for _ in range(2):
            self.chat.handle('chat.close', {'id': self.chat.active})

        restored = ChatController(Mock(), approve=Mock(return_value=True))
        studio = Studio(restored)
        self.addCleanup(studio.close)
        studio.choose(self.project)
        restored.restore(self.chat.snapshot())
        restored.handle('chat.new', {'id': restored.active})
        channel = PhoneActions(studio, controls=True, work=True)
        after = read(channel)
        self.assertEqual(before['chat']['id'], after['chat']['id'])
        self.assertRegex(before.get('draftScope', ''), '^[0-9a-f]{32}$')
        self.assertEqual(initial['draftScope'], before['draftScope'])
        self.assertNotEqual(after['draftScope'], before['draftScope'])
        self.assertEqual(read(channel)['draftScope'], after['draftScope'])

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

    def test_work_needs_both_grants_and_current_project_access(self):
        self.assertNotIn('work', self.original)
        for controls, work in ((False, True), (True, False), (1, True), (True, 1)):
            channel = PhoneActions(self.studio, controls=controls, work=work)
            view = channel.call('state', {})
            self.assertNotIn('work', view)
            with self.assertRaises(ValueError):
                channel.call('work', dict(id=view['chat']['id'], version=view['chat']['version'], text='edit'),
                             admission=nullcontext())
        self.channel.work = True
        view = self.channel.call('state', {})
        self.assertTrue(view['work']['canPrompt'])
        self.assertEqual(view['work']['promptReason'], '')
        self.assertFalse(view['work']['canStart'])  # No worker service in this window.
        self.assertTrue(view['work']['startReason'])
        for fields in ({'provider': 'other'}, {'model': 'other'}, {'window': 'ab' * 16}, {'interrupt': False},
                       {'work': True}, {'text': ' '}, {'text': 'password=fixture'}, {'text': 'x' * 8001}):
            with self.assertRaises(ValueError):
                self.admitted('work', {**self.current, 'text': 'edit', **fields})
        with self.assertRaises(ValueError):
            self.channel.call('work', dict(self.current, text='edit'))
        self.chat.workspace.resume_history = [('user', 'local context')]
        self.assertIn('context', self.channel.call('state', {})['work']['promptReason'].lower())
        with self.assertRaises(ValueError):
            self.admitted('work', dict(self.current, text='edit'))
        self.chat.workspace.resume_history = []
        self.chat.handle('chat.new', {'id': self.chat.active})
        with self.assertRaises(ValueError):
            self.admitted('work', dict(self.current, text='stale'))
        self.chat.workspace.project_access = False
        view = self.channel.call('state', {})
        self.assertTrue(view['chat']['canSend'])
        self.assertFalse(view['work']['canPrompt'])
        self.assertIn('computer', view['work']['promptReason'])
        with self.assertRaises(ValueError):
            self.admitted('work', dict(id=view['chat']['id'], version=view['chat']['version'], text='edit'))
        self.agent.ask.assert_not_called()

    def test_work_does_not_consume_or_extend_unselected_desktop_context(self):
        self.channel.work = True
        self.chat.configure({'suite.env_prompts': True})
        saved = [dict(who='user', text='desktop question'),
                 dict(who='hermes', text='desktop answer', provider='local', model='demo')]
        self.chat.restore({'active': 1, 'items': [dict(id=1, turn=1, name='Demo', messages=saved, ask=True,
                                                      provider='local', model='demo')]})
        before = self.channel.call('state', {})['chat']
        self.assertEqual(self.chat.state()['contextPairs'], 1)
        self.admitted('work', dict(id=before['id'], version=before['version'], text='new task'))
        self.drain()
        self.assertEqual(self.chat.state()['contextPairs'], 1)
        self.assertFalse(self.chat.state()['contextReady'])
        self.chat.handle('chat.context', dict(id=1, version=self.chat.state()['version']))
        self.assertEqual(self.chat.workspace.resume_history,
                         [('user', 'desktop question'), ('assistant', 'desktop answer')])
        self.agent.ask.assert_called_once_with('new task')

    def test_work_uses_real_project_tools_but_never_inherits_or_retains_session_history(self):
        from devtonic_suite.workspace import open_session
        path = self.project / 'sample.txt'
        path.write_bytes(b'original')
        ws = self.chat.workspace
        ws.factory = open_session  # Exercise native tool binding, without a live provider or subprocess.
        ws.launch_chain = Mock()
        self.chat.configure({'suite.env_prompts': True})
        self.channel.work = True
        sessions, results = [], []

        def session(**kwargs):
            item = Mock()
            sessions.append(item)

            def ask(text):
                _, plan = item.configure.call_args.args
                if text in ('approve', 'decline'):
                    tools = plan.project_tools
                    results.append(tools.call('read_file', {'path': path.name}))
                    results.append(tools.call('write_file', {'path': path.name, 'content': text}))
                    results.append(tools.call('terminal', {'command': 'python -m unittest'}))
                    results.append(tools.call('terminal', {'command': 'arbitrary'}))
                return 'DEVTONIC_ENV_REQUEST: EXAMPLE_NAME' if text != 'local' else 'Local reply'
            item.ask.side_effect = ask
            return item

        def remote(action, text):
            current = self.channel.call('state', {})['chat']
            sent = self.admitted(action, dict(id=current['id'], version=current['version'], text=text))
            self.assertFalse(sent['work']['canPrompt'])
            self.assertTrue(sent['work']['promptReason'])
            self.assertTrue(self.chat.state()['remoteTurn'])
            self.assertEqual(self.chat.state()['remoteWork'], action == 'work')
            self.drain()
            self.assertIsNone(self.chat.take_request())
            self.assertEqual(self.chat.state()['requests'], [])

        redact = Mock(side_effect=lambda text, **kw: text)
        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': SimpleNamespace(StudioSession=session),
                                       'agent.redact': SimpleNamespace(redact_sensitive_text=redact)}),
              patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'),
              patch('devtonic_suite.workspace.accounting'),
              patch('devtonic_suite.project_command._argv', return_value=[sys.executable]),
              patch('devtonic_suite.project_command._job', return_value=nullcontext()),
              patch('devtonic_suite.project_command._run', return_value=(0, 'fixture output')) as command):
            remote('send', 'chat only')
            self.assertIsNone(ws.plan.project_tools)
            remote('work', 'approve')
            self.assertEqual(path.read_bytes(), b'approve')
            self.assertEqual(results[0]['content'], 'original')
            redact.assert_any_call('original', force=True, redact_url_credentials=True)
            self.assertTrue(results[1]['ok'])
            self.assertEqual(results[2]['output'], 'fixture output')
            self.assertIn('error', results[3])
            self.assertEqual([c.args[4] for c in self.chat.approve.call_args_list], ['read', 'edit', 'terminal', 'output'])
            self.chat.approve.side_effect = lambda *args: args[4] in ('read', 'terminal')
            remote('work', 'decline')
            self.assertEqual(path.read_bytes(), b'approve')
            self.assertIn('error', results[5])
            self.assertIn('declined', results[6]['error'])
            self.assertNotIn('fixture output', str(results[6]))
            self.assertEqual(command.call_count, 2)
            for item in sessions[1:3]:
                options, plan = item.configure.call_args.args
                self.assertFalse(options['suite.env_prompts'])
                self.assertIsNone(plan.launch_chain)
                self.assertNotIn('start_worker_chain', [s['name'] for s in plan.schemas])
                item.ask.assert_called_once()
                item.close.assert_called_once()
                item.resume.assert_not_called()
            remote('send', 'still chat only')
            self.assertIsNone(ws.plan.project_tools)
            self.assertEqual([c.args[0] for c in sessions[0].ask.call_args_list], ['chat only', 'still chat only'])
            self.chat.handle('chat.send', dict(id=self.chat.active, provider='local', model='demo', text='local'))
            self.drain()
            self.assertIsNotNone(ws.plan.launch_chain)
            self.assertFalse(self.chat.state()['remoteWork'])
            self.assertEqual(len(sessions), 4)
            sessions[-1].ask.assert_called_once_with('local')
        snapshot = self.chat.snapshot()
        self.chat.reset_project(self.studio.project)
        self.chat.restore(snapshot)
        self.assertEqual(self.chat.state()['contextPairs'], 1)

    def test_retry_of_ordinary_phone_send_never_reuses_desktop_history_or_gains_tools(self):
        from devtonic_suite.workspace import open_session
        ws = self.chat.workspace
        ws.factory = open_session
        ws.launch_chain = Mock()
        self.chat.configure({'suite.env_prompts': True})
        self.channel.work = True
        destination = dict(id=self.chat.active, provider=self.chat.provider, model=self.chat.model)
        desktop, remote = Mock(), Mock()
        desktop.ask.return_value = 'desktop reply'
        remote.ask.side_effect = [RuntimeError('failed'), 'remote reply']
        adapter = SimpleNamespace(StudioSession=Mock(side_effect=[desktop, remote]))
        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': adapter}),
              patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'),
              patch('devtonic_suite.workspace.accounting')):
            self.chat.handle('chat.send', dict(destination, text='local'))
            self.drain()
            current = self.channel.call('state', {})['chat']
            self.admitted('send', dict(id=current['id'], version=current['version'], text='remote'))
            self.drain()
            self.assertTrue(self.chat.state()['canRetry'])
            self.chat.handle('chat.retry', destination)
            self.drain()
        desktop.ask.assert_called_once_with('local')
        self.assertEqual(remote.ask.call_count, 2)
        for call in remote.configure.call_args_list:
            options, plan = call.args
            self.assertFalse(options['suite.env_prompts'])
            self.assertIsNone(plan.project_tools)
            self.assertIsNone(plan.launch_chain)
        self.assertFalse(self.chat.state()['remoteWork'])
        self.assertTrue(self.chat.state()['remoteTurn'])

    def test_stop_targets_only_one_shot_work_and_cannot_retry_it_as_desktop_work(self):
        self.channel.work = True
        desktop, work = Mock(), Mock()
        self.chat._factory.side_effect = [desktop, work]
        desktop.ask.return_value = 'reply'
        entered, release = Event(), Event()
        def hold(text):
            entered.set()
            release.wait(3)
            return 'late'
        work.ask.side_effect = hold
        destination = dict(id=self.chat.active, provider=self.chat.provider, model=self.chat.model)
        self.chat.handle('chat.send', dict(destination, text='first'))
        self.drain()
        current = self.channel.call('state', {})['chat']
        try:
            active = self.admitted('work', dict(id=current['id'], version=current['version'], text='hold'))['chat']
            self.assertTrue(entered.wait(1))
            self.admitted('stop', dict(id=active['id'], version=active['version']))
            work.cancel.assert_called_once()
            desktop.cancel.assert_not_called()
        finally:
            release.set()
            self.drain()
        self.assertNotIn('late', str(self.chat.state()['messages']))
        self.assertFalse(self.chat.state()['canRetry'])
        with self.assertRaises(ValueError):
            self.chat.handle('chat.retry', destination)
        self.chat.handle('chat.send', dict(destination, text='next'))
        self.drain()
        self.assertEqual([c.args[0] for c in desktop.ask.call_args_list], ['first', 'next'])
        work.close.assert_called_once()

    def linked_host(self):
        host = Desktop.__new__(Desktop)
        host.worker = SimpleNamespace(studio=self.studio, jobs=Queue())
        host.closed = host.restarting = host.writing = host.modal = host.code_dirty = False
        host.signing_in = host.switching = None
        host.pending = set()
        host.wx = SimpleNamespace(CallAfter=lambda fn, *args, **kwargs: fn(*args, **kwargs))
        host.reply = host.deliver = Mock()
        host.state = self.studio.state()
        link = host.phone = PhoneLink('wss://example.test', bool, dict)
        link._status = 'linked'  # Already admitted by the transport. No network.
        link.work = self.channel.work
        return host

    def test_worker_titles_require_a_native_decision_for_the_same_link_and_workspace(self):
        from devtonic_suite.studio import decode
        host = self.linked_host()
        host.permissions = Mock()
        host.permissions.full_access.return_value = False
        host.permissions.count.return_value = 0
        link = host.phone
        host.decision = Mock(return_value=True)
        self.studio.chains = Mock(state={'error': '', 'runs': [dict(
            id='ac' * 16, revision=7, status='running', labels=['Build a roadmap', 'Review it'], results=[], phase='')]})
        self.enterContext(patch.dict(sys.modules, {'agent.redact': SimpleNamespace(redact_sensitive_text=lambda s, **kw: s)}))

        def request(name, **args):
            return decode(json.dumps(dict(name=name, args=args, token='local', id=42, epoch=self.studio.epoch)), 'local')

        def settings(name='access.status'):
            host.access_request(request(name))
            return host.reply.call_args.kwargs

        def read():
            result = Future()
            host.queue_phone(link, self.channel, 'state', {}, result)
            host.worker.jobs.get_nowait()()
            return result.result(timeout=1)

        share, hide = 'phone.shareWorkerTitles', 'phone.hideWorkerTitles'
        self.assertIsNotNone(request(share))
        for name in (share, hide):
            self.assertIsNone(request(name, enabled=True))
            with self.assertRaises(ValueError):
                self.channel.call(name, {})
        with self.assertRaises(ValueError):
            self.channel.call('state', {'workerTitles': True})
        self.assertNotIn('workerTitles', settings()['data'])  # legacy link without Workers
        self.assertIn('error', settings(share))
        host.decision.assert_not_called()
        link.controls = True
        before = read()
        self.assertIs(before['workerTitles'], False)
        self.assertNotIn('roadmap', str(before))
        for choice in (False, None, 'always', 1):
            host.decision.return_value = choice
            self.assertIs(settings(share)['data']['workerTitles'], False)
        host.decision.return_value = True
        with patch.object(host, '_phone_windows', object()), patch.object(link, 'windows', True):
            self.assertIs(settings(share)['data']['workerTitles'], True)
        warning = host.decision.call_args.args[1]
        self.assertIn(str(self.project), warning)
        self.assertIn('shared windows', warning)
        self.assertIn('prompt', warning)
        self.assertIn('checklist', warning)
        after = read()
        self.assertIs(after['workerTitles'], True)
        self.assertEqual(after['workers'][0]['title'], 'Build a roadmap')
        self.assertNotIn('Review it', str(after))
        self.assertNotIn('work', after)
        self.assertEqual(before['chat'], after['chat'])
        self.assertNotIn('roadmap', str(self.channel._worker))
        host.state['chat']['busy'] = True
        self.assertIs(settings(hide)['data']['workerTitles'], False)
        self.assertEqual(read(), before)
        host.state['chat']['busy'] = False
        for obj, field, value in ((host, 'phone', None), (host, 'closed', True), (self.studio, 'epoch', 88)):
            prior = getattr(obj, field)
            try:
                host.decision.side_effect = lambda *_: setattr(obj, field, value) or True
                self.assertIn('error', settings(share))
                self.assertIs(link.worker_titles, False)
                self.assertFalse(host.modal)
            finally:
                setattr(obj, field, prior)

    def test_worker_progress_fits_the_wire_with_full_unicode_history_and_window_list(self):
        from devtonic_suite.phone_link import _json
        rows = [dict(id=f'{i:032x}', revision=7, status='done', labels=['😀' * 100] * 32,
                     results=['private report'] * 32, phase='') for i in range(12)]
        self.studio.chains = Mock(state={'error': '', 'runs': rows})
        self.chat._chat.messages = [{'who': 'user', 'text': 'a' * 8000}] * 120
        self.chat._chat.plan = [{'content': '🧭' * 160, 'status': 'completed'}] * 100
        todos = [{'text': '💡' * 160, 'done': False}] * 100
        (self.project / 'devtonic.config.json').write_text(json.dumps(dict(todos=todos)), encoding='utf-8')
        with patch.dict(sys.modules, {'agent.redact': SimpleNamespace(redact_sensitive_text=lambda s, **kw: s)}):
            data = self.channel.call('state', {}, worker_titles=True)
            self.assertNotIn('workers', PhoneActions(self.studio).call('state', {}, worker_titles=True))
        self.assertEqual(len(data['workers']), 12)
        self.assertNotIn('private', str(data['workers']))
        self.assertLess(len(json.dumps(data['workers'])), 24000)
        self.assertEqual(data['workers'][0]['title'], '😀' * 63 + '…')
        self.assertTrue(data['chat']['messages'])
        windows = [dict(id=f'{i:032x}', slot=i + 1, project='😀' * 128) for i in range(32)]
        payload = _json(dict(data=dict(data, window=windows[0]['id'], windows=windows)))
        self.assertLess(len(payload.encode()), 261000)

    def test_project_decision_restricts_phone_polls_and_pause_reply_until_closed(self):
        self.channel.work = True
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
                for field, reason in [('canPrompt', 'promptReason'), ('canStart', 'startReason')]:
                    self.assertFalse(view['work'][field])
                    self.assertIn('approval', view['work'][reason])

        host.modal = host._project_decision = False
        restored = request()
        self.assertTrue(restored['chat']['canSend'])
        self.assertEqual(restored['chat']['sendReason'], '')
        self.assertTrue(restored['workers'][0]['canResume'])
        self.assertTrue(restored['work']['canPrompt'])

    def test_desktop_unlink_during_final_project_check_prevents_phone_turn(self):
        self.check_unlink('send')

    def test_desktop_unlink_during_final_project_check_prevents_phone_work(self):
        self.channel.work = True
        self.check_unlink('work')

    def check_unlink(self, action):
        host = self.linked_host()
        link = host.phone
        entered, release = Event(), Event()
        check = self.chat._check_project

        def checking():
            entered.set()
            release.wait(4)
            return check()

        result = Future()
        host.queue_phone(link, self.channel, action, {**self.current, 'text': 'Do not send'}, result)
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
