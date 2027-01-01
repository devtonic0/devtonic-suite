"""The phone boundary needs no desktop, local profile or external service."""
import json
from queue import Queue
import re
import secrets
import ssl
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import phone_link
from devtonic_suite.phone_link import PhoneLink

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import serve
    from websockets.version import version
    TRANSPORT = int(version.split('.')[0]) >= 15
except ImportError:
    TRANSPORT = False


def wait_for(predicate):
    end = time.monotonic() + 4
    while not predicate():
        if time.monotonic() >= end:
            raise AssertionError('Timed out waiting for phone link')
        time.sleep(.01)


class BoundaryTests(unittest.TestCase):
    def test_only_bare_wss_origins_or_explicit_numeric_loopback(self):
        for origin in ('wss://relay.example', 'wss://relay.example:443',
                       'wss://192.0.2.1:65535', 'wss://[2001:db8::1]:1'):
            link = PhoneLink(origin, bool, dict)
            self.assertFalse(bool(link.invitation()))
            link.close()
        for origin in (None, '', 'https://relay.example', 'ws://127.0.0.1:1234', 'WSS://host',
                       'wss://', 'wss://[::1]host', 'wss://relay.example:0',
                       'wss://host:65536', 'wss://host:-5', 'wss://host:443:55',
                       'wss://host:', 'wss://host:0443', 'wss://host:abc',
                       'wss://@host', 'wss://a:b@host', 'wss://host?', 'wss://host#',
                       'wss://host/room', 'wss://host/', 'wss://host%2f', 'wss://host\\foo',
                       'wss://-host', 'wss://a..b', 'wss://127.1', 'wss://0x7f000001',
                       ' wss://host', 'wss://ho\nst', 'wss://other host', 'wss://host\x00'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                PhoneLink(origin, bool, dict)
        for origin in ('ws://localhost:1', 'ws://127.0.0.1', 'ws://127.0.0.1:0',
                       'ws://127.0.0.1:65536', 'ws://127.0.0.1.example:1', 'ws://[::1]:1'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                PhoneLink(origin, bool, dict, allow_loopback=True)

    def test_worker_title_grant_does_not_survive_restore_or_revocation_during_dispatch(self):
        record = Mock(controls=True, work=False, windows=True)
        record.load.return_value = ('wss://example.test/v1/' + 'a' * 32, b'x' * 32)
        dispatch = Mock()
        link = PhoneLink.restore(record, dispatch)
        link._status = 'linked'
        self.assertIs(link.worker_titles, False)
        link.set_worker_titles(True)
        self.assertIs(link.worker_titles, True)
        self.assertIs(PhoneLink.restore(record, dispatch).worker_titles, False)
        record.save.assert_not_called()

        def late(*_):
            link.set_worker_titles(False)
            link.set_worker_titles(True)  # A fresh permission must not revive an old reply.
            return dict(workerTitles=True, workers=[dict(title='private job', stageTitle='private stage',
                        checklist=dict(done=1, total=2, live=True, current='private task'))])

        dispatch.side_effect = late
        with patch.object(phone_link, '_encode', return_value='frame') as encode:
            link._request(Mock(), dict(name='state', id='abc', args={}))
        reply = encode.call_args.args[0]
        self.assertNotIn('private', str(reply))
        self.assertIs(reply['data']['workerTitles'], False)
        self.assertEqual(reply['data']['workers'][0]['checklist']['done'], 1)
        link.close()
        self.assertIs(link.worker_titles, False)
        with self.assertRaises(ValueError):
            link.set_worker_titles(True)

    def test_offline_does_not_invite_or_block_the_gui(self):
        calls = []
        release = Event()

        def unavailable(url):
            calls.append(url)
            release.wait(3)
            raise OSError('private')

        link = PhoneLink('wss://relay.example', bool, dict, transport=unavailable)
        self.addCleanup(link.close)
        self.addCleanup(release.set)
        link.start()
        link.start()
        wait_for(lambda: calls)
        self.assertEqual(link.status(), 'connecting')
        self.assertFalse(bool(link.invitation()))
        release.set()
        wait_for(lambda: link.status() == 'offline')
        self.assertFalse(bool(link.invitation()))
        self.assertEqual(len(calls), 1)
        link.close()
        link.close()
        link.start()
        self.assertEqual(link.status(), 'closed')

    def test_window_scopes_are_exact_and_cannot_unlink_another_window(self):
        target = {'window': 'af' * 16}
        for name, args in [('state', {}), ('send', dict(id=1, version=2, text='Hello')),
                           ('workerStop', dict(id=3, version=4, run='aa' * 16))]:
            self.assertTrue(phone_link._valid_action(name, {**target, **args}))
            for bad in (True, None, 1, 'ab' * 15, 'zz' * 16, '00' * 16 + '\n', '../window'):
                self.assertFalse(phone_link._valid_action(name, dict(args, window=bad)))
        self.assertFalse(phone_link._valid_action('unlink', target))
        self.assertFalse(phone_link._valid_action('state', dict(target, project='workspace')))

    def test_remote_work_actions_accept_only_prompts_stages_or_project_queue(self):
        scope = {'id': 1, 'version': 7}
        for fields in (scope, dict(scope, window='ac' * 16)):
            for name, extra in [('work', {'text': 'Check the build'}), ('workerStart', {'steps': ['Check', 'Test']}),
                                ('workerQueue', {})]:
                args = {**fields, **extra}
                self.assertTrue(phone_link._valid_action(name, args), name)
                for key in ('provider', 'model', 'root', 'tools', 'approval', 'command', 'full', 'allow'):
                    self.assertFalse(phone_link._valid_action(name, {**args, key: 'anything'}))
                self.assertFalse(phone_link._valid_action(name, dict(args, version=True)))
        for text in (None, '', ' ', 'a' * 8001, '\ud800', '\x00'):
            self.assertFalse(phone_link._valid_action('work', dict(scope, text=text)))
        limit = ['😀' * 4000] * 6 + ['x' * 4000]  # Exactly 100,000 UTF-8 bytes.
        for steps in (limit, ['Check\n\tthis'] * 32):
            self.assertTrue(phone_link._valid_action('workerStart', dict(scope, steps=steps)))
        for steps in (None, 'one', [], [False], [''], ['a'] * 33, ['b' * 4001], ['\ud800'], ['a\x00'],
                      ['x' * 4000] * 26, limit + ['x'], ['password=fixture']):
            self.assertFalse(phone_link._valid_action('workerStart', dict(scope, steps=steps)))

    def test_action_allowlist_even_without_optional_dependencies(self):
        active = {'id': 1, 'version': 0}
        target = dict(active, run='ac' * 16)
        for op in ('workerPause', 'workerResume', 'workerStop'):
            args = target if op == 'workerStop' else dict(target, revision=5)
            self.assertTrue(phone_link._valid_action(op, args))
            for bad in (dict(args, run='aa'), dict(args, run='x' * 32), dict(args, id=False),
                        dict(args, command='anything'), dict(args, revision=True), active):
                self.assertFalse(phone_link._valid_action(op, bad))
        self.assertFalse(phone_link._valid_action('workerStart', target))
        self.assertFalse(phone_link._valid_action('workerStop', dict(target, revision=1)))
        for name, args in [('state', {}), ('unlink', {}), ('send', dict(active, text='a' * 8000)),
                           ('new', active), ('stop', active), ('select', dict(active, target=2))]:
            self.assertTrue(phone_link._valid_action(name, args))
        for name, args in [('state', []), ('unlink', active), ('chat.send', active), ('stop', {}),
                           ([], {}), ('new', dict(active, id=True)), ('new', dict(active, version=-1)),
                           ('select', dict(active, target=2**53)), ('select', dict(active, target=False)),
                           ('send', dict(active, text='  ')), ('send', dict(active, text='a' * 8001)),
                           ('send', dict(active, text='\ud800')), ('send', dict(active, text='\0')),
                           ('send', dict(active, text='hello', tools=True))]:
            self.assertFalse(phone_link._valid_action(name, args))


@unittest.skipUnless(TRANSPORT, 'requires cryptography and websockets 15+')
class LoopbackTests(unittest.TestCase):
    """Act as the phone at the far end of a real WebSocket. No relay required."""

    def setUp(self):
        self.now = 1_800_000_000
        self.confirmed = []
        self.actions = []
        self.accept = True
        self.result = {'project': 'café'}
        self.peers = Queue()
        self.release = Event()
        self.server = serve(self.connected, '127.0.0.1', 0, close_timeout=.5)
        self.origin = f'ws://127.0.0.1:{self.server.socket.getsockname()[1]}'
        worker = Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.release.set)

    def connected(self, peer):
        self.peers.put(peer)
        self.release.wait(12)

    def confirm(self, code):
        self.confirmed.append(code)
        return self.accept

    def dispatch(self, name, args):
        self.actions.append((name, args))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def open(self):
        self.link = PhoneLink(self.origin, self.confirm, self.dispatch,
                              allow_loopback=True, clock=lambda: self.now)
        self.addCleanup(self.link.close)
        self.link.start()
        self.peer = self.peers.get(timeout=4)
        wait_for(lambda: self.link.status() == 'waiting')
        raw = self.link.invitation()
        self.assertTrue(' ' not in raw, 'invitation must be compact')
        invite = json.loads(raw)
        self.assertEqual(set(invite), {'v', 'url', 'secret', 'expires'})
        self.assertEqual((invite['v'], invite['expires']), (1, self.now + 120))
        self.assertRegex(self.peer.request.path, r'^/v1/[0-9a-f]{32}$')
        self.assertEqual(invite['url'], self.origin + self.peer.request.path)
        self.room = self.peer.request.path.rsplit('/', 1)[1]
        self.assertTrue(bool(re.fullmatch('[0-9a-f]{64}', invite['secret'])))
        self.secret = bytes.fromhex(invite['secret'])
        self.key = self.secret

    def frame(self, body, direction='phone', room=None, key=None):
        nonce = secrets.token_bytes(12)
        aad = f'devtonic:1:{room or self.room}:{direction}'.encode()
        plain = body if isinstance(body, bytes) else json.dumps(body, separators=(',', ':')).encode()
        return (nonce + AESGCM(key or self.key).encrypt(nonce, plain, aad)).hex()

    def response(self):
        raw = self.peer.recv(timeout=3)
        self.assertTrue(isinstance(raw, str) and len(raw) <= 524288 and bool(re.fullmatch('[0-9a-f]+', raw)))
        frame = bytes.fromhex(raw)
        aad = f'devtonic:1:{self.room}:desktop'.encode()
        plain = AESGCM(self.key).decrypt(frame[:12], frame[12:], aad)
        return json.loads(plain)

    def pair(self, *, acknowledge=True):
        self.open()
        attempt = dict(type='pair', at=self.now, id=secrets.token_hex(16), code='002395')
        self.peer.send(self.frame(attempt))
        reply = self.response()
        self.assertEqual(set(reply), {'type', 'at', 'id', 'key'})
        self.assertEqual((reply['type'], reply['at'], reply['id']), ('linked', self.now, attempt['id']))
        self.assertTrue(bool(re.fullmatch('[0-9a-f]{64}', reply['key'])))
        self.key = bytes.fromhex(reply['key'])
        self.assertFalse(self.key == self.secret)
        if not acknowledge:
            return
        self.assertEqual(self.ask()['data'], self.result)
        self.actions.clear()
        wait_for(lambda: self.link.status() == 'linked')
        self.assertFalse(bool(self.link.invitation()))
        self.assertEqual(self.confirmed, ['002395'])

    def request(self, name='state', args=None, **changes):
        return {**dict(type='request', at=self.now, id=secrets.token_hex(16),
                       name=name, args={} if args is None else args), **changes}

    def ask(self, name='state', args=None):
        message = self.request(name, args)
        self.peer.send(self.frame(message))
        reply = self.response()
        self.assertEqual((reply['type'], reply['at'], reply['id']), ('reply', self.now, message['id']))
        return reply

    def test_tls_checks_host_and_disables_proxies_and_logging(self):
        with patch('websockets.sync.client.connect', side_effect=OSError) as connect:
            with self.assertRaises(OSError):
                phone_link._connect('wss://relay.example/v1/' + '0' * 32)
        kwargs = connect.call_args.kwargs
        self.assertIsNone(kwargs['proxy'])
        self.assertTrue(kwargs['logger'].disabled)
        self.assertTrue(kwargs['ssl'].check_hostname)
        self.assertEqual(kwargs['ssl'].verify_mode, ssl.CERT_REQUIRED)
        self.assertIsNone(kwargs['ssl'].keylog_filename)
        self.assertEqual(kwargs['max_size'], 524288)

    def test_wall_clock_rollback_cannot_extend_an_invitation(self):
        with patch.object(phone_link, 'monotonic', return_value=10) as clock:
            self.open()
            self.now -= 60
            clock.return_value = 130
            self.assertFalse(bool(self.link.invitation()))
            self.assertEqual(self.link.status(), 'expired')

    def test_real_redirect_is_not_followed(self):
        def redirect(connection, request):
            response = connection.respond(302, 'Moved')
            response.headers['Location'] = self.origin + '/somewhere-else'
            return response

        server = serve(self.connected, '127.0.0.1', 0, process_request=redirect)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        url = f'ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/' + '0' * 32
        from websockets.exceptions import InvalidStatus
        with self.assertRaises(InvalidStatus):
            phone_link._connect(url)
        self.assertTrue(self.peers.empty())

    def test_pair_actions_and_unlink(self):
        self.pair()
        active = {'id': 2, 'version': 0}
        for name, args in [('state', {}), ('send', dict(active, text='hello 😊')), ('stop', active),
                           ('new', active), ('select', dict(active, target=1))]:
            self.assertEqual(self.ask(name, args)['data'], self.result)
            self.assertEqual(self.actions[-1], (name, args))
        self.assertIs(self.ask('unlink')['data'], True)
        wait_for(lambda: self.link.status() == 'closed')
        self.assertEqual(len(self.actions), 5)
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)

    def test_only_confirmed_link_survives_a_new_transport_until_phone_unlinks(self):
        record = Mock()
        self.pair(acknowledge=False)
        with self.assertRaises(ValueError):
            self.link.remember(record)
        record.save.assert_not_called()
        self.ask()
        self.link.remember(record)
        saved = record.save.call_args.args
        self.assertTrue(saved == (self.origin + '/v1/' + self.room, self.key))
        self.link.close()
        record.clear.assert_not_called()
        self.now += 86400
        record.load.return_value = saved
        self.link = PhoneLink.restore(record, self.dispatch, clock=lambda: self.now, allow_loopback=True)
        self.addCleanup(self.link.close)
        self.assertFalse(self.link.invitation())
        self.assertEqual(self.link.status(), 'reconnecting')
        self.link.start()
        self.peer = self.peers.get(timeout=4)
        self.assertTrue(self.peer.request.path == '/v1/' + self.room)
        self.assertEqual(self.ask()['data'], self.result)
        self.assertEqual(len(self.confirmed), 1)
        self.assertIs(self.ask('unlink')['data'], True)
        record.clear.assert_called_once_with()
        wait_for(lambda: self.link.status() == 'closed')

    def test_desktop_unlink_sends_authenticated_notice_and_removes_saved_link(self):
        self.pair()
        record = Mock()
        self.link.remember(record)
        self.link.close(unlink=True)
        self.assertEqual(self.link.status(), 'closed')
        record.clear.assert_called_once_with()
        notice = self.response()
        self.assertEqual(set(notice), {'type', 'id', 'at'})
        self.assertEqual(notice['type'], 'unlinked')
        self.assertEqual(notice['at'], self.now)
        self.assertRegex(notice['id'], r'^[a-f0-9]{32}$')

    def test_unlink_notice_precedes_socket_exit_when_dispatch_returns(self):
        self.pair()
        self.link.remember(Mock())
        dispatching, sending, resume = Event(), Event(), Event()
        socket = self.link._socket
        send = socket.send

        def dispatch(name, args):
            dispatching.set()
            sending.wait(3)
            return self.result

        def delayed_notice(frame):
            sending.set()
            resume.wait(3)
            send(frame)

        self.link._dispatch = dispatch
        self.peer.send(self.frame(self.request()))
        self.assertTrue(dispatching.wait(3))
        with patch.object(socket, 'send', delayed_notice):
            try:
                self.link.close(unlink=True)
                self.assertTrue(sending.wait(3))
                self.assertEqual(self.link.status(), 'closed')
                # No late reply and no early close from the receive loop.
                with self.assertRaises(TimeoutError):
                    self.peer.recv(timeout=.2)
            finally:
                resume.set()
            self.assertEqual(self.response()['type'], 'unlinked')
            with self.assertRaises(ConnectionClosed):
                self.peer.recv(timeout=2)

    def test_unlink_still_revokes_access_when_notice_cannot_be_encoded(self):
        self.pair()
        record = Mock()
        self.link.remember(record)
        with patch.object(phone_link, '_encode', side_effect=OSError):
            self.link.close(unlink=True)
        record.clear.assert_called_once_with()
        self.assertEqual(self.link.status(), 'closed')
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)

    def test_restore_never_issues_an_invitation_or_connects_to_an_unsafe_address(self):
        record = Mock()
        record.load.return_value = None
        self.assertIsNone(PhoneLink.restore(record, self.dispatch))
        for saved in [(self.origin + '/v1/' + 'a' * 32, secrets.token_bytes(32)),
                      ('wss://example.test/v1/short', secrets.token_bytes(32)),
                      ('wss://example.test/v1/' + 'a' * 32, b'')]:
            record.load.return_value = saved
            with self.assertRaises(ValueError):
                PhoneLink.restore(record, self.dispatch)
        self.assertTrue(self.peers.empty())

    def test_unlink_storage_failure_never_confirms_or_keeps_accepting_actions(self):
        self.pair()
        record = Mock()
        record.clear.side_effect = OSError('private')
        self.link.remember(record)
        self.peer.send(self.frame(self.request('unlink')))
        wait_for(lambda: self.link.status() == 'unavailable')
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)
        self.assertFalse(self.actions)

    def test_missing_key_receipt_never_completes_pairing_or_accepts_a_write(self):
        self.pair(acknowledge=False)
        self.assertEqual(self.link.status(), 'confirming')
        self.assertFalse(self.link.invitation())
        self.peer.send(self.frame(self.request('new', {'id': 1, 'version': 2})))
        self.peer.send(self.frame(self.request('workerStart', dict(id=1, version=2, steps=['password=fixture']))))
        with self.assertRaises(TimeoutError):
            self.peer.recv(timeout=.2)
        self.assertFalse(self.actions)
        self.now += 120
        self.assertEqual(self.link.status(), 'expired')

    def test_phone_can_revoke_instead_of_confirming_receipt(self):
        self.pair(acknowledge=False)
        self.assertIs(self.ask('unlink')['data'], True)
        wait_for(lambda: self.link.status() == 'closed')
        self.assertFalse(self.actions)

    def test_rejected_pair_ends_invitation_without_issuing_key(self):
        self.accept = False
        self.open()
        attempt = dict(type='pair', at=self.now, id=secrets.token_hex(16), code='123456')
        for bad in [dict(attempt, code='１２３４５６'), dict(attempt, code=123456),
                    dict(attempt, extra=True), dict(attempt, at=self.now - 61), self.request()]:
            self.peer.send(self.frame(bad))
        self.peer.send(self.frame(attempt))
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=3)
        self.assertEqual(self.confirmed, ['123456'])
        self.assertFalse(self.actions)
        self.assertEqual(self.link.status(), 'closed')
        self.assertFalse(bool(self.link.invitation()))

    def test_expiry_during_confirmation_discards_late_approval(self):
        self.confirm = lambda code: self.release.wait(4)
        self.open()
        self.peer.send(self.frame(dict(type='pair', at=self.now, id=secrets.token_hex(16), code='234567')))
        wait_for(lambda: self.link.status() == 'confirming')
        self.assertFalse(bool(self.link.invitation()))
        self.now += 120
        wait_for(lambda: self.link.status() == 'expired')
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)
        self.release.set()
        self.assertFalse(bool(self.link.invitation()))

    def test_offline_qr_is_hidden_and_never_renewed(self):
        self.open()
        self.peer.close()
        wait_for(lambda: self.link.status() == 'offline')
        self.assertFalse(bool(self.link.invitation()))
        self.now += 119
        self.peer = self.peers.get(timeout=4)
        wait_for(lambda: self.link.status() == 'waiting')
        self.assertEqual(json.loads(self.link.invitation())['expires'], self.now + 1)
        self.now += 1
        self.assertFalse(bool(self.link.invitation()))
        self.assertEqual(self.link.status(), 'expired')
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)

    def test_close_while_dispatch_is_held_discards_answer_and_queued_work(self):
        def hold(name, args):
            self.actions.append(name)
            self.release.wait(5)
            return self.result

        self.pair()
        self.link._dispatch = hold
        for _ in range(2):
            self.peer.send(self.frame(self.request()))
        wait_for(lambda: self.actions)
        start = time.monotonic()
        self.link.close()
        self.assertLess(time.monotonic() - start, .5)
        self.assertEqual(self.link.status(), 'closed')
        with self.assertRaises(ConnectionClosed):
            self.peer.recv(timeout=2)
        self.release.set()
        self.assertEqual(self.actions, ['state'])

    def test_only_authenticated_fresh_strict_actions_reach_dispatch(self):
        self.pair()
        good = self.request()
        frame = self.frame(good)
        bad = [frame.upper(), bytes.fromhex(frame), frame[:-1], 'zz', 'aa',
               ('0' if frame[0] != '0' else '1') + frame[1:], self.frame(good, direction='desktop'),
               self.frame(good, room='other'), self.frame(good, key=self.secret),
               self.frame(b'\xff'), self.frame(b'[]'), self.frame(b'[' * 2000 + b']' * 2000),
               self.frame(b'{"name":"stop",' + json.dumps(good).encode()[1:]),
               self.frame(dict(good, at=float('nan'))), self.frame(dict(good, at=float(self.now))),
               self.frame(dict(good, at=self.now - 61)), self.frame(dict(good, at=self.now + 61)),
               self.frame(dict(good, id='A' * 32)), self.frame(dict(good, type='reply')),
               self.frame(dict(good, name='files.list')), self.frame(dict(good, args={'extra': True})),
               self.frame(dict(good, extra=True)), self.frame(dict(good, name='unlink', args={'force': True}))]
        for value in bad:
            self.peer.send(value)
        self.assertEqual(self.ask()['data'], self.result)
        self.assertEqual(self.actions, [('state', {})])

    def test_private_worker_stages_get_one_sanitized_refusal_before_dispatch(self):
        self.pair()
        message = 'Worker not started. Remove private data from the stages and try again.'
        for route in ({}, {'window': 'ac' * 16}):
            with self.subTest(route=route), self.assertNoLogs('devtonic_suite', level='DEBUG'):
                self.actions.clear()
                args = dict(route, id=1, version=2, steps=['Review', 'password=fixture'])
                denied = self.request('workerStart', args)
                clean = dict(args, steps=['Review', 'Test'])
                frame = self.frame(denied)
                self.peer.send(frame)
                self.peer.send(frame)
                self.peer.send(self.frame(dict(denied, args=clean)))  # Reusing the ID cannot launch work.
                reply = self.response()
                self.assertIs(reply.get('rejected'), True)
                self.assertEqual(reply, dict(type='reply', at=self.now, id=denied['id'], rejected=True, error=message))
                self.assertFalse(self.actions)
                self.assertEqual(self.ask('workerStart', clean)['data'], self.result)
                self.assertEqual(self.actions, [('workerStart', clean)])
                self.assertEqual(self.ask()['data'], self.result)

    def test_private_stage_does_not_turn_a_malformed_or_stale_request_into_a_reply(self):
        self.pair()
        private = 'password=fixture'
        args = dict(id=1, version=2, steps=[private])
        invalid = [dict(args, steps=[private, item]) for item in (None, ' ', 'x\r', '\ud800', 'x' * 4001)]
        invalid.extend([dict(args, steps=[private] * 33), dict(args, steps=[private] + ['a' * 4000] * 25),
                        dict(args, version=True), dict(args, window='bad'), dict(args, extra=True)])
        for bad in invalid:
            self.peer.send(self.frame(self.request('workerStart', bad)))
        self.peer.send(self.frame(self.request('workerStart', args, at=self.now - 61)))
        self.assertEqual(self.ask()['data'], self.result)
        self.assertEqual(self.actions, [('state', {})])

    def test_queue_not_started_reason_is_fixed_and_exclusive_to_a_missing_selector(self):
        from devtonic_suite.worker_queue import MissingQueueSelector
        self.pair()
        self.result = MissingQueueSelector()
        self.result.args = ('local detail',)
        message = 'Queue not started. This project has no scripts/chain/queue.mjs. Use custom stages or recover in desktop Chat.'
        for route in ({}, {'window': 'ac' * 16}):
            self.assertEqual(self.ask('workerQueue', dict(route, id=1, version=2))['error'], message)
        self.result = ValueError(message)
        self.assertEqual(self.ask('workerQueue', dict(id=1, version=2))['error'], phone_link._FAILURE)

    def test_worker_dispatch_error_is_not_a_definite_refusal(self):
        self.pair()
        for error in (RuntimeError, ValueError):
            with self.subTest(error=error):
                self.result = error('private stage text')
                reply = self.ask('workerStart', dict(id=1, version=2, steps=['private stage text']))
                self.assertEqual(set(reply), {'type', 'id', 'at', 'error'})
                self.assertNotIn('private stage text', reply['error'])

    def test_reconnect_rejects_duplicate_id_through_entire_skew_window(self):
        self.pair()
        send = self.request('send', {'id': 1, 'version': 1, 'text': 'once'}, at=self.now + 60)
        raw = self.frame(send)
        self.peer.send(raw)
        self.assertEqual(self.response()['id'], send['id'])
        self.peer.close()
        wait_for(lambda: self.link.status() == 'reconnecting')
        self.assertFalse(bool(self.link.invitation()))
        self.peer = self.peers.get(timeout=4)
        self.assertEqual(self.peer.request.path, '/v1/' + self.room)
        self.now += 120
        self.peer.send(raw)
        self.peer.send(self.frame(dict(send, at=self.now)))
        self.assertEqual(self.ask()['data'], self.result)
        self.assertEqual([a for a, _ in self.actions], ['send', 'state'])
        self.assertEqual(self.link.status(), 'linked')

    def test_wall_clock_rollback_cannot_reopen_an_evicted_request(self):
        self.pair()
        raw = self.frame(self.request())
        self.peer.send(raw)
        self.response()
        self.now += 121
        self.ask()
        self.now -= 121
        self.peer.send(raw)
        with self.assertRaises(TimeoutError):
            self.peer.recv(timeout=.2)
        self.assertEqual(len(self.actions), 2)

    def test_capacity_does_not_evict_a_replayable_write(self):
        self.pair()
        with patch.object(phone_link, '_MAX_IDS', 3):  # Includes the initial state acknowledgement.
            first = self.request(at=self.now + 60)
            self.peer.send(self.frame(first))
            self.response()
            self.ask()
            self.peer.send(self.frame(self.request()))
            self.peer.send(self.frame(first))
            with self.assertRaises(TimeoutError):
                self.peer.recv(timeout=.2)
            self.now += 121
            self.assertEqual(self.ask()['data'], self.result)
        self.assertEqual(len(self.actions), 3)

    def test_only_public_errors_not_private_exceptions_or_bad_payloads(self):
        self.pair()
        self.result = ValueError('Refresh the chat.')
        self.assertEqual(self.ask()['error'], 'Refresh the chat.')
        for outcome in [RuntimeError('private'), {'message': 'x' * 262144}, float('nan'), object()]:
            self.result = outcome
            reply = self.ask()
            self.assertEqual(set(reply), {'type', 'id', 'at', 'error'})
            self.assertTrue(bool(reply['error']) and 'private' not in reply['error'])
